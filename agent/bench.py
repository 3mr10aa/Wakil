"""قياس سرعة المحرك على جهاز المستخدم — بالزرار، مش بأمر يلزقه.

`llama-bench.exe` اللي جوّه الحزمة هو اللي بيقيس (نفس نسخة llama.cpp بتاعة
المحرك)، على **الموديل اللي البرنامج نزّله بنفسه**. النتيجة بتتحفظ في
`data/engine-bench.json`، وبعدها `engine_local` بتقراها وتختار عدد الطبقات
على الكارت من رقم مقيس مش من افتراض.

القياس في الخلفية: الواجهة ما بتتجمّدش، وبتسأل على الحالة.

الأمانة في الأرقام:
* اللي بيتقاس هو اللي `llama-bench` بيطبعه: توكن/ث للقراءة والتوليد.
* الذاكرة في الجدول **تقدير** من حجم الموديل والكاش، ومكتوب عليها كده.
* لو مفيش كارت، السطر بيقول «مفيش كارت — كله على المعالج» بدل ما يدّعي.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

_LOCK = threading.RLock()
_STATE: dict = {"state": "idle", "step": 0, "steps": [], "results": [],
                "best": None, "gpu": "", "error": None, "at": None,
                "model": "", "seconds": 0}
FILE_NAME = "engine-bench.json"


# ── مكان الملفات ────────────────────────────────────────────────────────
def bench_path(root: Path) -> Path:
    return Path(root) / "data" / FILE_NAME


def _binary(root: Path) -> Path | None:
    from .engine_local import EnginePaths
    p = EnginePaths(Path(root)).engine_dir / "llama-bench.exe"
    return p if p.is_file() else None


def _model(models_dir: Path) -> Path | None:
    if not Path(models_dir).is_dir():
        return None
    found = sorted(Path(models_dir).glob("*.gguf"))
    return found[0] if found else None


def saved(root: Path) -> dict | None:
    p = bench_path(root)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def best_ngl(root: Path) -> int | None:
    """عدد الطبقات اللي القياس قال إنه أحسن — None يعني مفيش قياس."""
    data = saved(root)
    if not data:
        return None
    best = data.get("best") or {}
    ngl = best.get("ngl")
    return int(ngl) if isinstance(ngl, int) else None


def state() -> dict:
    with _LOCK:
        return json.loads(json.dumps(_STATE, ensure_ascii=False))


# ── التنفيذ ─────────────────────────────────────────────────────────────
def _parse_md(out: str) -> dict:
    """صفوف llama-bench في وضع markdown → {pp: t/s, tg: t/s, ngl, threads}.

    بنقرا العناوين الأول (اسم العمود ومكانه)، وبعدين كل صف بيتفسّر على
    أساسهم — عشان ترتيب الأعمدة بيتغيّر حسب الإعدادات (type_k/type_v وngl
    بيظهروا ويختفوا).
    """
    header: list[str] = []
    got: dict = {}
    for raw in out.splitlines():
        line = raw.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not header:
            if any(c.lower() in ("model", "test") for c in cells):
                header = [c.lower() for c in cells]
            continue
        if all(set(c) <= set("-: ") for c in cells if c):
            continue
        row = dict(zip(header, cells))
        test = row.get("test", "")
        m = re.match(r"^(pp|tg)(\d+)", test)
        if not m:
            continue
        speed = None
        for cell in cells:
            hit = re.match(r"^([\d.]+)\s*±", cell)
            if hit:
                speed = float(hit.group(1))
                break
        if speed is None:
            continue
        got.setdefault(m.group(1), speed)
        if row.get("ngl", "").isdigit():
            got["ngl"] = int(row["ngl"])
        if row.get("threads", "").isdigit():
            got["threads"] = int(row["threads"])
    return got


def _run_one(binary: Path, model: Path, extra: list[str], seconds: int = 180) -> dict:
    cmd = [str(binary), "-m", str(model), "-p", "64", "-n", "32", "-r", "2",
           "-o", "md"] + extra
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=seconds,
                             creationflags=(0x08000000 if os.name == "nt" else 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": str(exc)[:200]}
    text = (out.stdout or "") + (out.stderr or "")
    parsed = _parse_md(text)
    if not parsed.get("tg"):
        return {"error": (text.strip().splitlines() or ["لا مخرج"])[-1][:200]}
    return parsed


def start(root: Path, models_dir: Path) -> dict:
    """بيبدأ القياس في الخلفية مرة واحدة."""
    with _LOCK:
        if _STATE["state"] == "running":
            return state()
        _STATE.update({"state": "running", "step": 0, "steps": [], "results": [],
                       "best": None, "error": None, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    threading.Thread(target=_work, args=(Path(root), Path(models_dir)),
                     name="engine-bench", daemon=True).start()
    return state()


def _work(root: Path, models_dir: Path) -> None:
    started = time.time()
    binary = _binary(root)
    model = _model(models_dir)
    if binary is None:
        _fail("llama-bench.exe مش موجود جنب المحرك")
        return
    if model is None:
        _fail("مفيش موديل منزّل — نزّل موديل الأول")
        return
    try:
        from .placement import read_hardware
        hw = read_hardware(models_dir)
        gpu = hw.get("gpu") or ""
    except Exception:                                  # noqa: BLE001
        gpu = ""
    threads = max(1, (os.cpu_count() or 2) - 1)
    size_mb = round(model.stat().st_size / (1024 * 1024))

    variants = [
        ("cpu", ["-ngl", "0", "-t", str(threads), "-fa", "1"], "كله على المعالج"),
        ("gpu_all", ["-ngl", "99", "-t", str(threads), "-fa", "1"], "كل الطبقات على الكارت"),
    ]
    with _LOCK:
        _STATE.update({"model": model.name, "gpu": gpu, "size_mb": size_mb,
                       "steps": [v[0] for v in variants], "steps_done": 0})
    for key, flags, label in variants:
        got = _run_one(binary, model, flags)
        row = {"key": key, "label": label, "flags": " ".join(flags),
               "tg": got.get("tg"), "pp": got.get("pp"),
               "ngl": got.get("ngl"), "size_mb": size_mb,
               "memory_note": f"تقدير: {size_mb} ميجا أوزان + كاش السياق"}
        if got.get("error"):
            row["error"] = got["error"]
        with _LOCK:
            _STATE["results"].append(row)
            _STATE["steps_done"] = len(_STATE["results"])

    results = _STATE["results"]
    usable = [r for r in results if r.get("tg")]
    best = max(usable, key=lambda r: r["tg"]) if usable else None
    if best and best["key"] == "gpu_all":
        best = dict(best, note="الكارت أسرع — هستخدم كل الطبقات عليه")
    elif usable:
        best = dict(best, note="المعالج أسرع أو مساوي — هستخدم المعالج")
    data = {"gpu": gpu, "model": model.name, "size_mb": size_mb,
            "results": results, "best": best,
            "seconds": round(time.time() - started, 1),
            "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        p = bench_path(root)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    with _LOCK:
        _STATE.update({"state": "done", "best": best, "seconds": data["seconds"]})
    try:
        from . import oplog
        oplog.emit("bench", "قياس المحرك خلص",
                   best=(best or {}).get("key"), tg=(best or {}).get("tg"),
                   seconds=data["seconds"])
    except Exception:                                  # noqa: BLE001
        pass


def _fail(message: str) -> None:
    with _LOCK:
        _STATE.update({"state": "error", "error": message})
