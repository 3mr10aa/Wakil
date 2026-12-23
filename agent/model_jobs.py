"""تنزيل الموديل في الخلفية، وحالة واحدة يقراها اللي بيسأل.

الفكرة: الشاشة ما تستناش التنزيل. الطلب بيدوّر الحالة هنا، والواجهة بتسأل
عليها كل ثانية. الحالة بتتحفظ في ملف جنب الموديلات عشان آخر نتيجة تفضل
موجودة بعد إعادة التشغيل — زي ما عمرو بيحب: يقرا آخر حاجة حصلت.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from . import gguf_fetch

_LOCK = threading.RLock()
_STATE: dict = {"key": None, "state": "idle", "done": 0, "total": 0,
                "text": "مفيش تنزيل شغال", "path": None, "error": None,
                "at": None}


def _state_path(models_dir: Path) -> Path:
    return Path(models_dir) / "download-state.json"


def _save(models_dir: Path) -> None:
    try:
        _state_path(models_dir).parent.mkdir(parents=True, exist_ok=True)
        _state_path(models_dir).write_text(
            json.dumps(_STATE, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def load_saved(models_dir: Path) -> dict:
    p = _state_path(models_dir)
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                with _LOCK:
                    _STATE.update({k: data.get(k, _STATE[k]) for k in _STATE})
        except (OSError, ValueError):
            pass
    return state()


def state() -> dict:
    with _LOCK:
        return dict(_STATE)


def _set(**kw) -> None:
    with _LOCK:
        _STATE.update(kw)
        _STATE["at"] = time.strftime("%Y-%m-%d %H:%M:%S")


def start(key: str | None, models_dir: Path) -> dict:
    """بيبدأ التنزيل مرة واحدة. لو واحد شغال، بيرجّع حالته بدل ما يبدأ تاني."""
    if not key:
        # مفيش اختيار صريح: نختار حسب رام الجهاز، ونقول السبب في الحالة.
        key = gguf_fetch.choose_key(gguf_fetch.physical_ram_gb())
    with _LOCK:
        if _STATE["state"] == "downloading" and _STATE["key"] == key:
            return state()
        if key not in gguf_fetch.MODELS:
            raise gguf_fetch.FetchError(f"موديل غير معروف: {key!r}")
        _set(key=key, state="downloading", done=0,
             total=gguf_fetch.MODELS[key].approx_bytes,
             text=gguf_fetch.progress_text(0, gguf_fetch.MODELS[key].approx_bytes),
             error=None, path=None)
    # مساحة كافية قبل ما نبدأ ٤٫٧ جيجا: رسالة عربي واضحة أحسن من فشل نص الطريق.
    try:
        import shutil

        spec = gguf_fetch.MODELS[key]
        free = shutil.disk_usage(str(Path(models_dir))).free
        need = int(spec.approx_bytes * 1.1) + (512 << 20)
        if free < need:
            _set(state="error", error="no_space",
                 text=(f"محتاج {gguf_fetch.human_size(need)} والمتاح "
                       f"{gguf_fetch.human_size(free)} — نضّف موديلات قديمة الأول."))
            _save(Path(models_dir))
            return state()
    except OSError:
        pass
    _save(Path(models_dir))

    def run() -> None:
        try:
            out = gguf_fetch.fetch(
                key, Path(models_dir),
                progress=lambda d, t: (_set(done=d, total=t,
                                            text=gguf_fetch.progress_text(d, t))),
                # الاتصال اتقطع: الشاشة تقول إننا بنكمّل من اللي اتنزّل،
                # مش تسيب أمرو يفتكر إن التنزيل ابتدى من الأول.
                on_stall=lambda d, t: (_set(
                    done=d, total=t, state="downloading",
                    text=(f"اتنزّل {gguf_fetch.human_size(d)} من "
                          f"{gguf_fetch.human_size(t)} — الاتصال اتقطع، بنكمّل"))))
            _set(state="done", done=out.get("bytes") or _STATE["done"],
                 text="الموديل اتنزّل واتحقق من بصمته", path=out.get("path"))
        except Exception as exc:                      # noqa: BLE001 — بتتحول لحالة
            _set(state="error", text=f"التنزيل ما كمّلش: {exc}", error=str(exc))
        finally:
            _save(Path(models_dir))

    threading.Thread(target=run, daemon=True).start()
    return state()
