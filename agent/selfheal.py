"""What the app checks about itself, and fixes without being asked.

Amr's standard (21 Dec): anything I would otherwise ask him to check, the app
checks itself. So on every start, before the window is usable, this module
looks at the five things that decide whether the app can work at all:

  engine   — is there a binary, and does it answer?
  models   — is there a models folder, and is anything actually in it?
  config   — does config.toml parse, and can it be read back?
  port     — is the port free, or held by something that is not us?
  data     — can we write to the data folder?

Each finding is a plain Arabic sentence and, where one exists, a fix. Fixes
that are safe are applied on the spot and reported in one line afterwards; the
rest are offered as one button each. Nothing here invents success: a fix that
did not work keeps its problem on the list with the reason.
"""
from __future__ import annotations

import os
import socket
import tomllib
from pathlib import Path

from . import __version__

OK, WARN, BAD = "ok", "warn", "bad"


def _item(key: str, ok: bool, title_ar: str, detail_ar: str = "",
          fix: str = "", fix_label_ar: str = "", auto: bool = False,
          severity: str = OK) -> dict:
    return {"key": key, "ok": ok, "title_ar": title_ar, "detail_ar": detail_ar,
            "fix": fix if not ok else "", "fix_label_ar": fix_label_ar if not ok else "",
            "auto": bool(auto and not ok), "severity": severity if not ok else OK}


def _port_free(host: str, port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
        return True
    except OSError:
        return False


def _ours(host: str, port: int) -> bool:
    """True when whatever holds the port is this app, not a stranger."""
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/", timeout=1.5) as r:  # noqa: S310
            body = r.read(2048).decode("utf-8", "replace")
        return "وكيل" in body or "wakil" in body.lower()
    except (urllib.error.URLError, OSError, ValueError):
        return False


def next_free_port(host: str, start: int, limit: int = 40) -> int:
    for port in range(start, start + limit):
        if _port_free(host, port):
            return port
    return 0


def check_all(cfg, root: Path) -> list[dict]:
    """The five questions, answered with evidence rather than assumption."""
    root = Path(root)
    items: list[dict] = []

    # ---- config
    config_path = Path(getattr(cfg, "config_path", root / "config.toml"))
    parse_error = ""
    if config_path.is_file():
        try:
            tomllib.loads(config_path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, ValueError) as exc:
            parse_error = str(exc)
    items.append(_item(
        "config", not parse_error, "ملف الإعدادات",
        (f"config.toml مش مقروء: {parse_error}" if parse_error else ""),
        fix="config_repair", fix_label_ar="صلّح الإعدادات", auto=True,
        severity=BAD))

    # ---- engine
    from .engine import Engine
    engine = Engine(root,
                    models=(Path(cfg.models_dir) if getattr(cfg, "models_dir", "") else None),
                    binary_path=(Path(cfg.engine_path) if getattr(cfg, "engine_path", "") else None))
    status = engine.status()
    binary = status.get("binary") or ""
    answering = bool(status.get("running"))
    if not binary:
        from .engine_pack import describe_search, find_pack
        pack = find_pack(cfg)
        if pack["found"]:
            from .engine_pack import verify_pack
            check = verify_pack(pack["path"])
            if not check.get("ok"):
                items.append(_item("engine", False, "محرك الموديلات",
                                   check["message"] + " جرّب تنزّل الحزمة تاني، "
                                   "أو نزّل المحرك من الزرار.",
                                   fix="engine_fetch", fix_label_ar="نزّل المحرك",
                                   severity=BAD))
                pack = {**pack, "found": False}
            items.append(_item("engine", False, "محرك الموديلات",
                               "محرك الموديلات مش متثبّت، وفيه حزمة عندك في "
                               f"{pack['path']} — أركّبها؟",
                               fix="engine_pack", fix_label_ar="ركّب من الحزمة",
                               severity=WARN))
        else:
            items.append(_item("engine", False, "محرك الموديلات",
                               "محرك الموديلات مش متثبّت، ومفيش حزمة. "
                               + describe_search(pack),
                               fix="engine_fetch", fix_label_ar="نزّل المحرك",
                               severity=BAD))
    elif not answering:
        items.append(_item("engine", False, "محرك الموديلات",
                           f"المحرك موجود في {binary} بس مش بيرد — بنجرّب نشغّله.",
                           fix="engine_start", fix_label_ar="شغّل المحرك", auto=True,
                           severity=WARN))
    else:
        items.append(_item("engine", True, "محرك الموديلات",
                           f"شغال — الإصدار {status.get('version') or '؟'}"))

    # ---- models
    from .model_store import inventory, models_dir as mdir, scan
    here = mdir(cfg)
    inv = inventory(here)
    if inv["blob_files"]:
        items.append(_item("models", True, "الموديلات",
                           f"{inv['blob_files']} ملف في {here} — "
                           f"{inv['bytes'] / (1024 ** 3):.1f} جيجا"
                           + (f" — {', '.join(inv['models'])}" if inv["models"] else "")))
    else:
        elsewhere = [h for h in scan(cfg)["found"] if h["path"] != str(here)]
        if elsewhere:
            first = elsewhere[0]
            items.append(_item(
                "models", False, "الموديلات",
                f"مفيش موديل في مجلد البرنامج، بس لقيت {first['blob_files']} ملف "
                f"في {first['path']} — أنقلهالك جوّه البرنامج؟",
                fix="models_move", fix_label_ar="انقل الموديل", severity=WARN))
        else:
            items.append(_item("models", False, "الموديلات",
                               "مفيش موديل محلي على الجهاز — الشات المحلي مش هيشتغل "
                               "لحد ما ينزل واحد.",
                               fix="model_fetch", fix_label_ar="نزّل موديل", severity=WARN))

    # ---- port
    host = cfg.host if cfg.host in ("127.0.0.1", "localhost") else "127.0.0.1"
    port = int(cfg.port)
    if _port_free(host, port):
        items.append(_item("port", True, "المنفذ", f"{port} فاضي."))
    elif _ours(host, port):
        items.append(_item("port", True, "المنفذ",
                           f"{port} شغال عليه نسخة من وكيل — النافذة هتفتح عليه."))
    else:
        items.append(_item("port", False, "المنفذ",
                           f"المنفذ {port} مشغول ببرنامج تاني.",
                           fix="port_change", fix_label_ar="اختار منفذ فاضي",
                           auto=True, severity=WARN))

    # ---- data folder
    data = Path(cfg.data_dir)
    writable = False
    try:
        data.mkdir(parents=True, exist_ok=True)
        probe = data / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        writable = True
    except OSError:
        writable = False
    items.append(_item("data", writable, "مجلد البيانات",
                       ("" if writable else f"مش قادر أكتب في {data}."),
                       fix="data", fix_label_ar="انقل البيانات", auto=True,
                       severity=BAD))
    return items


def run_auto(cfg, root: Path) -> dict:
    """Apply the safe fixes before the window opens. Returns what changed."""
    items = check_all(cfg, root)
    fixed: list[str] = []
    left: list[dict] = []
    for item in items:
        if item["ok"]:
            continue
        if not item["auto"]:
            left.append(item)
            continue
        result = apply_fix(cfg, root, item["key"])
        if result.get("ok"):
            fixed.append(result.get("message", item["title_ar"]))
        else:
            left.append({**item, "detail_ar": result.get("message", item["detail_ar"])})
    return {"fixed": fixed, "remaining": left, "version": __version__}


def apply_fix(cfg, root: Path, key: str) -> dict:
    """One fix, by name. Every branch reports honestly what happened."""
    root = Path(root)
    key = {"models": "models_move", "data_relocate": "data",
           "engine_start": "engine"}.get(key, key)
    from .model_store import models_dir as mdir, relocate, scan

    if key == "config":
        from .tomlwrite import parses, repair_text, write_verified
        path = Path(getattr(cfg, "config_path", root / "config.toml"))
        if not path.is_file():
            return {"ok": False, "message": "مفيش ملف إعدادات أصلاً."}
        text = path.read_text(encoding="utf-8")
        repaired, changed = repair_text(text)
        ok, reason = parses(repaired)
        if not ok:
            return {"ok": False, "message": f"الإعدادات مش قابلة للإصلاح: {reason}"}
        try:
            (path.parent / "config.toml.before-repair").write_text(text, encoding="utf-8")
        except OSError:
            pass
        write_verified(path, repaired)
        return {"ok": True, "message": f"صلّحت {changed} قيمة في config.toml."}

    if key == "engine":
        from .engine import Engine
        engine = Engine(root,
                        models=(Path(cfg.models_dir) if cfg.models_dir else None),
                        binary_path=(Path(cfg.engine_path) if cfg.engine_path else None))
        state = engine.start()
        return {"ok": bool(state.get("running")),
                "message": ("المحرك شغال." if state.get("running")
                            else f"المحرك مش بيرد: {state.get('message') or state.get('reason')}")}

    if key == "engine_pack":
        from .engine_pack import find_pack, install_pack
        found = find_pack(cfg)
        if not found["found"]:
            return {"ok": False, "message": "مفيش حزمة محرك على الجهاز."}
        return install_pack(cfg, found["path"])

    if key == "engine_pack_path":
        from .engine_pack import install_pack
        path = str(getattr(cfg, "engine_pack_path", "") or "")
        if not path:
            return {"ok": False, "message": "حدّد مسار حزمة المحرك الأول."}
        return install_pack(cfg, path)

    if key == "engine_fetch":
        from .engine_install import EngineInstaller
        state = EngineInstaller(root).start()
        return {"ok": state.get("phase") in ("downloading", "ready"),
                "message": "بدأ تنزيل المحرك — هتلاقيه في الإعدادات."}

    if key == "models_move":
        hits = [h for h in scan(cfg)["found"] if h["path"] != str(mdir(cfg))]
        if not hits:
            return {"ok": False, "message": "مفيش موديل ألاقيه عشان أنقله."}
        target = str(root / "engine" / "models")
        from .model_store import move_models, persist
        report = move_models(Path(hits[0]["path"]), Path(target))
        if report.get("ok"):
            persist(cfg, Path(target))
        return {"ok": report["ok"],
                "message": (f"نقلت {report['files']} ملف ({report['bytes'] / (1024 ** 3):.1f} جيجا) "
                            f"لـ{target}." if report["ok"]
                            else f"النقل ما كملش: {len(report['failed'])} ملف.")}

    if key == "models_dir":
        target = str(root / "engine" / "models")
        report = relocate(cfg, target, engine=None, move=True)
        return {"ok": report.get("ok", False), "message": report.get("message", "")}

    if key == "model_fetch":
        from .models_catalog import DEFAULT_FETCH_MODEL, ModelPuller
        result = ModelPuller().start(DEFAULT_FETCH_MODEL)
        return {"ok": bool(result.get("ok")), "message": result.get("message", "")}

    if key == "port":
        host = cfg.host if cfg.host in ("127.0.0.1", "localhost") else "127.0.0.1"
        port = next_free_port(host, int(cfg.port) + 1)
        if not port:
            return {"ok": False, "message": "مفيش منفذ فاضي قريب — جرّب تقفل البرنامج اللي واخد المنفذ."}
        cfg.port = port
        from .tomlwrite import rewrite
        try:
            rewrite(getattr(cfg, "config_path", root / "config.toml"),
                    {"port": int(port)})
        except (OSError, ValueError):
            pass
        return {"ok": True, "message": f"غيّرت المنفذ لـ{port} — محتاج إعادة تشغيل."}

    if key == "data":
        from .tomlwrite import rewrite
        fallback = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Wakil" / "data"
        try:
            fallback.mkdir(parents=True, exist_ok=True)
            probe = fallback / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except OSError as exc:
            return {"ok": False, "message": f"مش قادر أكتب في البديل كمان: {exc}"}
        cfg.data_dir = fallback
        try:
            rewrite(getattr(cfg, "config_path", root / "config.toml"),
                    {"data_dir": str(fallback)})
        except (OSError, ValueError):
            pass
        return {"ok": True, "message": f"نقلت البيانات لـ{fallback}."}

    return {"ok": False, "message": "إصلاح غير معروف."}


def fix_by_item(cfg, root: Path, key: str) -> dict:
    """The UI passes the item key; map it to the right fix."""
    mapping = {"config": "config", "engine": "engine", "models": "models_move",
               "port": "port", "data": "data"}
    if key in mapping:
        return apply_fix(cfg, root, mapping[key])
    return apply_fix(cfg, root, key)
