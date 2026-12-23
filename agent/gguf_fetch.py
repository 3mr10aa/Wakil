"""تنزيل موديل GGUF جوه التطبيق: ببصمة، وباستكمال، وبسطر تقدّم بالعربي.

قرار عمرو 2026-12-22: التطبيق هو اللي بينزّل الموديل في مجلده، ويتحقق من
البصمة، ويستكمل لو النت قطع، ويعرض التقدّم بكلامه هو. مفيش «روح حمّل الملف
من Hugging Face وحطّه في المجلد» — ده شغل التطبيق.

القواعد:
* البصمة **بعد** التنزيل، والملف ما بيتسمّاش باسمه النهائي غير لما تطابق.
  بصمة مختلفة = الملف بيتمسح والخطأ بيقول البصمة اللي وصلت فعلًا.
* الاستكمال بـ`Range` على ملف `.part`: النت بيقطع، والتطبيق بيكمّل من مكانه.
* لو السيرفر رجّع حجم مختلف عن اللي عنده، بنكمّل من اللي عندنا ونكمّل
  للآخر — مفيش نسخ من الأول بلا داعي.
* التقدّم بيتحسب من بايتات وصلت/الحجم الكلي اللي السيرفر قاله، مش من تخمين.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

HF = "https://huggingface.co"


@dataclass(frozen=True)
class ModelFile:
    key: str
    repo: str
    filename: str
    sha256: str
    approx_bytes: int
    label: str
    min_ram_gb: float = 0.0      # أقل رام تليق بيه؛ الاختيار بيبدأ من هنا
    note: str = ""

    @property
    def url(self) -> str:
        return f"{HF}/{self.repo}/resolve/main/{self.filename}"


#: الملفات المسموح تنزيلها. أي اسم برّه الجدول مرفوض — مفيش نص حر بيوصل لشبكة.
MODELS: dict[str, ModelFile] = {
    # قرار عمرو 2026-12-22: موديل مفتوح مابيرفضش، وأكبر من 3B. النسخ
    # «abliterated» اتشال منها اتجاه الرفض من الأوزان — ده اللي طلبه بالاسم،
    # والقرار قراره. البصمات اتأكدت من Hugging Face (x-linked-etag) بنفسي.
    # المتفق عليه صباح 2026-12-22 (07:37) — نفس موديل أولاما huihui_ai/
    # qwen2.5-abliterate:7b لكن بصيغة GGUF، لأن أولاما خرج من الصورة.
    "qwen2.5-7b-instruct-abliterated-q4_k_m": ModelFile(
        key="qwen2.5-7b-instruct-abliterated-q4_k_m",
        repo="mradermacher/Qwen2.5-7B-Instruct-abliterated-GGUF",
        filename="Qwen2.5-7B-Instruct-abliterated.Q4_K_M.gguf",
        sha256="72a55f16d3fe3647f5e4bd4a59bd3db000cc61f0e050f51993176e5bcbf0f93c",
        approx_bytes=4_683_074_560,
        label="Qwen2.5 7B Instruct abliterated — Q4_K_M (المتفق عليه)",
        min_ram_gb=8.0,
        note="ده الموديل المتفق عليه: قالب Qwen2.5 بيعلن الأدوات، والأوزان 4.68 جيجا.",
    ),
    "huihui-qwen3.5-9b-abliterated-q4_k_m": ModelFile(
        key="huihui-qwen3.5-9b-abliterated-q4_k_m",
        repo="mradermacher/Huihui-Qwen3.5-9B-abliterated-GGUF",
        filename="Huihui-Qwen3.5-9B-abliterated.Q4_K_M.gguf",
        sha256="ea1858ef4dc4b648b8dbb44612962a0333e945060dd0545ac0f28d7c4416e4b3",
        approx_bytes=5_627_045_248,
        label="Huihui Qwen3.5 9B abliterated — Q4_K_M (مش المتفق عليه)",
        min_ram_gb=16.0,
        note="مش المتفق عليه — ده اختيار من عندنا، بيتعرض كخيار بس وما بيتختارش تلقائيًا.",
    ),
    "huihui-qwen3.5-9b-abliterated-q3_k_m": ModelFile(
        key="huihui-qwen3.5-9b-abliterated-q3_k_m",
        repo="mradermacher/Huihui-Qwen3.5-9B-abliterated-GGUF",
        filename="Huihui-Qwen3.5-9B-abliterated.Q3_K_M.gguf",
        sha256="5a9dd2c815674a38ee8f1d8c5beddda609dd6ae8a3142e451de45333a074cfd0",
        approx_bytes=4_616_185_216,
        label="Huihui Qwen3.5 9B abliterated — Q3_K_M (مش المتفق عليه)",
        min_ram_gb=8.0,
        note="مش المتفق عليه — نسخة أصغر من الـ9B، للعرض كخيار بس.",
    ),
    "huihui-qwen3.5-4b-abliterated-q4_k_m": ModelFile(
        key="huihui-qwen3.5-4b-abliterated-q4_k_m",
        repo="mradermacher/Huihui-Qwen3.5-4B-abliterated-GGUF",
        filename="Huihui-Qwen3.5-4B-abliterated.Q4_K_M.gguf",
        sha256="423f10b6ec2d99c3378143d7cd3b80eb4887b3ed92103103ac59173b404f4f7c",
        approx_bytes=2_707_514_688,
        label="Huihui Qwen3.5 4B abliterated — Q4_K_M (أقل من 8 جيجا رام)",
        min_ram_gb=0.0,
        note="الاختيار الآمن للأجهزة الصغيرة.",
    ),
}

DEFAULT_KEY = "qwen2.5-7b-instruct-abliterated-q4_k_m"   # المتفق عليه
#: البديل لما الجهاز ما يشيلش الـ7B.
FALLBACK_KEY = "huihui-qwen3.5-4b-abliterated-q4_k_m"
#: خيارات مش متفقة عليها: تتعرض، وما تتختارش تلقائيًا أبدًا.
NOT_AGREED = {"huihui-qwen3.5-9b-abliterated-q4_k_m",
              "huihui-qwen3.5-9b-abliterated-q3_k_m"}


class FetchError(RuntimeError):
    pass


def sha256_of(path: Path, *, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def human_size(n: float) -> str:
    for unit in ("بايت", "كيلو", "ميجا", "جيجا"):
        if abs(n) < 1024 or unit == "جيجا":
            return f"{n:.1f} {unit}" if unit != "بايت" else f"{int(n)} بايت"
        n /= 1024
    return f"{n:.1f} جيجا"


def progress_text(done: int, total: int) -> str:
    """سطر التقدّم اللي عمرو بيقراه — بالعربي وبالحجم مش بالنسبة بس."""
    if total <= 0:
        return f"بننزّل… {human_size(done)}"
    pct = max(0, min(100, int(done * 100 / total)))
    return f"بننزّل الموديل: {pct}% ({human_size(done)} من {human_size(total)})"


def target_path(models_dir: Path, key: str) -> Path:
    spec = MODELS.get(key)
    if spec is None:
        raise FetchError(f"موديل غير معروف: {key!r}")
    return Path(models_dir) / spec.filename


def _cache_path(models_dir: Path) -> Path:
    return Path(models_dir) / "verified.json"


def _load_cache(models_dir: Path) -> dict:
    try:
        data = json.loads(_cache_path(models_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(models_dir: Path, data: dict) -> None:
    try:
        path = _cache_path(models_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _fingerprint(path: Path) -> dict:
    st = Path(path).stat()
    return {"size": int(st.st_size), "mtime": int(st.st_mtime)}


def installed(models_dir: Path, key: str, *, verify: bool = False) -> bool:
    """الملف موجود **وبالبصمة الصح** — الوجود لوحده مش دليل.

    البصمة بتتحسب مرة واحدة، وبتتخزن مع الحجم وتاريخ التعديل. بعد كده لو
    الحجم والتاريخ زي ما هما، بناخد البصمة من الكاش (الشاشة تفتح في لحظة)؛
    ولو اتغيروا بنحسبها من الأول (أي تلاعب في الملف بيتمسك).
    """
    spec = MODELS.get(key)
    if spec is None:
        return False
    path = Path(models_dir) / spec.filename
    if not path.is_file():
        return False
    try:
        now = _fingerprint(path)
    except OSError:
        return False
    cache = _load_cache(models_dir)
    hit = cache.get(spec.filename) or {}
    if (not verify and hit.get("sha256") == spec.sha256
            and hit.get("size") == now["size"] and hit.get("mtime") == now["mtime"]):
        return True
    try:
        got = sha256_of(path)
    except OSError:
        return False
    if got != spec.sha256:
        cache.pop(spec.filename, None)
        _save_cache(models_dir, cache)
        return False
    cache[spec.filename] = {"sha256": got, **now, "checked_at": int(time.time())}
    _save_cache(models_dir, cache)
    return True


#: مفيش بايت جديد قد المدة دي => المحاولة تتقطع ونكمّل من .part.
STALL_SECONDS = 20.0
#: محاولات متتالية من غير أي بايت جديد قبل ما نقول إن التنزيل وقف.
MAX_STALLS = 8


def fetch(key: str, models_dir: Path, *, progress: Callable[[int, int], None] | None = None,
          timeout: float = STALL_SECONDS, chunk: int = 1 << 20,
          max_retries: int = MAX_STALLS, max_seconds: float = 0.0,
          url: str | None = None,
          on_stall: Callable[[int, int], None] | None = None) -> dict:
    """بينزّل الملف ويستكمل ويتحقق. بيرجّع dict بحالة واضحة، مش استثناء صامت.

    الميزانية **بالبايت مش بالمحاولات**: طالما في تقدّم التنزيل بيكمّل من
    `.part` مهما قطع؛ والفشل بس لما يعدّي ``max_retries`` محاولات ورا بعض
    من غير بايت واحد جديد (جفاف كامل). ده اللي بيخلي شبكة بتقطع تخلص
    التنزيل بدل ما ترميه.
    """
    spec = MODELS.get(key)
    if spec is None:
        raise FetchError(f"موديل غير معروف: {key!r}")
    models_dir = Path(models_dir)
    models_dir.mkdir(parents=True, exist_ok=True)
    final = models_dir / spec.filename
    part = models_dir / (spec.filename + ".part")
    link = url or spec.url

    if final.is_file() and installed(models_dir, key):
        if progress:
            progress(final.stat().st_size, final.stat().st_size)
        try:
            from . import oplog
            oplog.emit("dl", "الموديل اتنزّل واتحقق", name=final.name,
                       bytes=final.stat().st_size)
        except Exception:
            pass
        return {"ok": True, "path": str(final), "already": True, "sha256": spec.sha256}

    started = time.time()
    stalls = 0
    attempt = 0
    last_error = ""
    while True:
        attempt += 1
        if max_seconds and time.time() - started > max_seconds:
            raise FetchError(f"التنزيل أخد أكتر من {int(max_seconds)} ثانية ووقف")
        have = part.stat().st_size if part.is_file() else 0
        req = urllib.request.Request(link, headers={"User-Agent": "wakil/0.0.2"})
        if have:
            req.add_header("Range", f"bytes={have}-")
        before = have
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                total = 0
                length = resp.headers.get("Content-Length")
                if resp.status == 206:
                    rng = resp.headers.get("Content-Range", "")
                    total = int(rng.rsplit("/", 1)[-1]) if "/" in rng else 0
                elif length:
                    total = int(length)
                    have = 0                      # السيرفر بعت من الأول
                mode = "ab" if have else "wb"
                done = have
                with part.open(mode) as fh:
                    while True:
                        block = resp.read(chunk)
                        if not block:
                            break
                        fh.write(block)
                        done += len(block)
                        if progress:
                            progress(done, total or spec.approx_bytes)
                        try:
                            from . import oplog
                            _pct = int(100 * done / (total or spec.approx_bytes or 1))
                            if _pct % 10 == 0:
                                oplog.emit("dl", "تنزيل", pct=_pct, done=done,
                                           total=total or spec.approx_bytes)
                        except Exception:
                            pass
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError,
                http.client.HTTPException) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            gained = (part.stat().st_size if part.is_file() else 0) - before
            stalls = 0 if gained > 0 else stalls + 1
            if stalls >= max_retries:
                raise FetchError(
                    f"التنزيل وقف: {stalls} محاولات ورا بعض من غير أي بايت جديد "
                    f"(آخر خطأ: {last_error}). الملف الناقص محفوظ، وأول ما النت "
                    "يرجع هيكمّل من مكانه.") from exc
            if on_stall:
                have_now = part.stat().st_size if part.is_file() else 0
                on_stall(have_now, spec.approx_bytes)
            time.sleep(min(2 ** min(stalls, 4), 15))
            continue

        size = part.stat().st_size if part.is_file() else 0
        if total and size < total:
            # المحاولة قفلت قبل آخر الملف من غير استثناء: نكمّل من اللي عندنا.
            gained = size - before
            stalls = 0 if gained > 0 else stalls + 1
            if on_stall:
                on_stall(size, total)
            if stalls >= max_retries:
                raise FetchError(
                    f"التنزيل وقف عند {size} من {total} بايت. الملف الناقص محفوظ، "
                    "وأول ما النت يرجع هيكمّل من مكانه.")
            continue

        got = sha256_of(part)
        if got != spec.sha256:
            # الملف الغلط بيتمسح: ما بنسيبش ملفًا ببصمة مغلوطة في مجلد الموديلات.
            part.unlink(missing_ok=True)
            raise FetchError(
                "البصمة مختلفة، فالموديل مش هيتسطّب.\n"
                f"  المتوقع: {spec.sha256}\n  اللي وصل: {got}\n  الحجم: {size} بايت")
        os.replace(part, final)
        cache = _load_cache(models_dir)
        cache[spec.filename] = {"sha256": got, **_fingerprint(final),
                                "checked_at": int(time.time())}
        _save_cache(models_dir, cache)
        return {"ok": True, "path": str(final), "already": False,
                "sha256": spec.sha256, "bytes": final.stat().st_size,
                "attempts": attempt}


# ── اختيار الموديل حسب الجهاز، مش حسب تخمين ─────────────────────────────
def physical_ram_gb() -> float | None:
    """الرام الفعلية للجهاز. None لو مش قادر أقراها — مش تخمين."""
    try:
        if os.name == "nt":
            import ctypes

            class MEM(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MEM(); m.dwLength = ctypes.sizeof(MEM)
            if ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(m)):
                return round(m.ullTotalPhys / (1024 ** 3), 1)
            return None
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return round(int(line.split()[1]) / (1024 ** 2), 1)
    except Exception:
        return None
    return None


def choose_key(ram_gb: float | None, override: str | None = None) -> str:
    """المتفق عليه لو الجهاز يشيله، وإلا البديل. الـ9B ما بيتختارش تلقائيًا.

    8 جيجا رام أو أكتر → الـ7B المتفق عليه. أقل → الـ4B البديل.
    رام مش معروفة → البديل الأصغر (أسلم حاجة)، والسبب مكتوب للمستخدم.
    """
    if override and override in MODELS:
        return override
    if ram_gb is not None and ram_gb >= 8:
        return DEFAULT_KEY
    return FALLBACK_KEY


def choose_reason(ram_gb: float | None, key: str) -> str:
    """ليه اخترنا الملف ده — بالعربي، عشان عمرو يشوف السبب مش النتيجة بس."""
    spec = MODELS.get(key)
    if spec is None:
        return "موديل غير معروف."
    if ram_gb is None:
        return ("مش قادر أقرا رام الجهاز، فاخترت البديل الآمن: "
                + spec.filename + ". تقدر تغيّره.")
    if key in NOT_AGREED:
        return (f"ده اختيار يدوي: {spec.filename} — **مش المتفق عليه**. "
                "المتفق عليه هو Qwen2.5 7B abliterated Q4_K_M.")
    return (f"الجهاز فيه {ram_gb:g} جيجا رام، فاخترت {spec.filename} "
            f"({human_size(spec.approx_bytes)}). تقدر تغيّره من غير ما تسيب الاختيار الآمن.")
