"""تنضيف الموديلات القديمة: كشف على كل الأقراص، عرض الأول، وحذف بموافقة صريحة.

قرار عمرو ٢٣ ديسمبر ١٣:٤٥: عايز ميزة جوه وكيلي تنضّف الموديلات القديمة،
وبعدها ينزّل موديل جديد من جوه البرنامج.

القواعد اللي الكود ده بيحرسها:
* **مفيش حذف من غير عرض وموافقة صريحة**: الكشف بيرجّع قايمة، والحذف بيتنادى
  بس على عناصر من القايمة دي، وبسطر تأكيد مكتوب.
* **مفيش ملف مش موديل بيتلمس**: الامتداد لازم يكون امتداد موديل، والاسم ما
  يكونش ملف إعدادات/توكنزايزر، وحتى لو اسمه فيه «موديل» ما بيتحذفش لو مش
  من القايمة.
* **الحذف لسلة المحذوفات لو ممكن**، وإلا بيتنقل لمجلد `_trash` جوّه مجلد
  الموديلات (مفيش `unlink` مباشر).
* **كل حذف بيتسجل** في `cleanup-log.jsonl` بمساره وحجمه ومكانه الجديد.
"""
from __future__ import annotations

import json
import os
import shutil
import string
import subprocess
import time
from pathlib import Path

#: امتدادات الموديلات المعروفة. أي امتداد تاني ما بيتحذفش من هنا.
MODEL_EXTS = {".gguf", ".safetensors", ".bin", ".pt", ".pth", ".onnx", ".ggml"}

#: أسماء/أنماط ملفات **مش** موديلات حتى لو امتدادها من اللي فوق
#: (توكنزايزر، إعدادات، فهارس) — دي بتتلمس بس لو صاحبها بيتحذف.
NOT_MODELS = {
    "config.json", "tokenizer.json", "tokenizer_config.json", "vocab.json",
    "merges.txt", "special_tokens_map.json", "generation_config.json",
    "training_args.bin", "optimizer.pt", "scheduler.pt", "training_state.bin",
}

CONFIRM_LINE = "أوافق على حذف الموديلات"

#: مجلدات ما بنمشيش جوّاها أبدًا: نظام، برامج، سلّة محذوفات، مستودعات كود.
SKIP_DIRS = {
    "windows", "windows.old", "program files", "program files (x86)",
    "programdata", "system volume information", "$recycle.bin", "recovery",
    "appdata", "node_modules", ".git", ".venv", "venv", "__pycache__",
    "site-packages", "dist-packages", "temp", "tmp", "proc", "sys", "dev",
}

#: أسماء بتقول إن ده ملف موديل ناقص من محاولة تنزيل فاشلة.
PARTIAL_SUFFIX = ".part"

#: مجلدات الموديلات المعروفة على ويندوز/لينكس. الكشف بيدور فيها بس —
#: مش بيمشي على القرص كله (ده هيقعد ساعات).
KNOWN_SUBPATHS = (
    (".ollama", "models"),                 # Ollama
    (".cache", "lm-studio", "models"),     # LM Studio (جديد)
    (".lmstudio", "models"),               # LM Studio (قديم)
    ("AppData", "Local", "LM-Studio", "models"),
    (".cache", "huggingface", "hub"),      # Hugging Face cache
    ("models",),                           # مجلد موديلات عام
    ("Models",),
)


def _drives() -> list[Path]:
    """جذور الأقراص المتاحة — سي ودي وأي قرص تاني."""
    if os.name == "nt":
        out = []
        for letter in string.ascii_uppercase:
            root = Path(f"{letter}:\\")
            try:
                if root.exists():
                    out.append(root)
            except OSError:
                continue
        return out
    return [Path("/")]


def default_roots(wakili_models: Path | None = None, extra: list[str] | None = None) -> list[Path]:
    """أماكن البحث: مجلد وكيلي، أماكن الموديلات المعروفة على كل قرص، وأي إضافة."""
    found: list[Path] = []

    def add(p: Path) -> None:
        try:
            if p.is_dir() and p.resolve() not in [x.resolve() for x in found]:
                found.append(p)
        except OSError:
            return

    if wakili_models:
        add(Path(wakili_models))
    home = Path.home()
    for sub in KNOWN_SUBPATHS:
        add(home.joinpath(*sub))
    env_ollama = os.environ.get("OLLAMA_MODELS")
    if env_ollama:
        add(Path(env_ollama))
    for root in _drives():
        for sub in KNOWN_SUBPATHS:
            if len(sub) == 1:                  # «models» على جذر القرص بس
                add(root.joinpath(*sub))
    for item in extra or []:
        add(Path(item).expanduser())
    return found


def _is_model_file(path: Path) -> bool:
    name = path.name.lower()
    # بلوب في مخزن أولاما: مالوش امتداد، واسمه sha256-…، وأبوه مجلد blobs.
    if path.parent.name.lower() == "blobs" and name.startswith("sha256-"):
        return True
    if name in NOT_MODELS:
        return False
    if name.startswith("."):
        return False
    if name.endswith(PARTIAL_SUFFIX):          # ملف ناقص من تنزيل فاشل
        return Path(name[: -len(PARTIAL_SUFFIX)]).suffix in MODEL_EXTS
    return path.suffix.lower() in MODEL_EXTS


def _is_partial(path: Path) -> bool:
    return path.name.lower().endswith(PARTIAL_SUFFIX)


def _source_of(path: Path) -> str:
    parts = [p.lower() for p in path.parts]
    if ".ollama" in parts or "ollama" in parts:
        return "ollama"
    if any("lm-studio" in p or "lmstudio" in p for p in parts):
        return "lmstudio"
    if "hub" in parts and "huggingface" in parts:
        return "huggingface"
    return "wakili"


def discover(roots: list[Path], *, max_depth: int = 8,
             deadline_seconds: float = 20.0,
             notes: list | None = None) -> list[dict]:
    """كل الموديلات تحت الأماكن دي — بمسارها وحجمها وآخر تعديل ومصدرها.

    بيدور على كل القرص بس **بيسيب** مجلدات النظام والبرامج والمستودعات، وبيوقف
    بعد ``deadline_seconds`` ويرجّع اللي لقاه (الفحص مش هيعطّل الشاشة).

    ``notes``: لو اتبعتت، بتتملي باللي الفحص **ما قدرش** يقراه (مجلد بلا صلاحية،
    أو الوقت خلص). من غيرها، مجلد فيه جيجابايتات كان يختفي من الشاشة في سكوت.
    """
    items: list[dict] = []
    seen: set[str] = set()
    stop_at = time.time() + max(1.0, float(deadline_seconds))
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            if notes is not None:
                notes.append({"path": str(root), "why": "المسار مش موجود أو مش مجلد"})
            continue
        base_depth = len(root.parts)

        def _walk_error(err, _notes=notes):
            if _notes is not None:
                _notes.append({"path": str(getattr(err, "filename", "") or ""),
                               "why": f"{type(err).__name__}: {err}"})

        for current, dirs, files in os.walk(root, onerror=_walk_error):
            if time.time() > stop_at:
                if notes is not None:
                    notes.append({"path": str(root), "why":
                                  "الفحص وقف عند المهلة — يمكن فيه موديلات ما اتشافتش"})
                break
            here = Path(current)
            if len(here.parts) - base_depth >= max_depth:
                dirs[:] = []
            dirs[:] = [d for d in dirs
                       if not d.startswith("_trash")
                       and d.lower() not in SKIP_DIRS
                       and not d.startswith(".")]
            for name in files:
                path = here / name
                if not _is_model_file(path):
                    continue
                try:
                    st = path.stat()
                    key = str(path.resolve()).lower()
                except OSError as exc:
                    if notes is not None:
                        notes.append({"path": str(path),
                                      "why": f"مش مقروء: {type(exc).__name__}"})
                    continue
                if key in seen:
                    continue
                seen.add(key)
                items.append({"path": str(path), "name": path.name,
                              "size": int(st.st_size), "mtime": int(st.st_mtime),
                              "source": _source_of(path),
                              "partial": _is_partial(path)})
    items.sort(key=lambda x: (-x["size"], x["name"]))
    return items


#: أرقام هندية — كل رقم في نص عربي عند أمرو بيتكتب هندي.
#: أرقام بس — النقطة والفاصلة في الجُمَل تفضل زي ما هي.
_AR = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
_MONTHS_AR = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو",
              "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")


def ar(text) -> str:
    """كل رقم في النص بيتحول هندي، والفاصلة العشرية بتبقى عربية."""
    return str(text).translate(_AR)


def when_text(ts: float) -> str:
    """تاريخ بالعربي المفهوم: «٢٠ ديسمبر ٢٠٢٦ · ١١:٢٠ ص»."""
    try:
        lt = time.localtime(float(ts))
    except (TypeError, ValueError, OSError):
        return ""
    hour = lt.tm_hour % 12 or 12
    ampm = "ص" if lt.tm_hour < 12 else "م"
    return ar(f"{lt.tm_mday} {_MONTHS_AR[lt.tm_mon - 1]} {lt.tm_year} · "
              f"{hour}:{lt.tm_min:02d} {ampm}")


_UNITS = ("بايت", "كيلو", "ميجا", "جيجا", "تيرا")


def _unit_index(n: float) -> int:
    i = 0
    n = abs(n)
    while n >= 1024 and i < len(_UNITS) - 1:
        n /= 1024
        i += 1
    return i


def human(n: float, unit: str | None = None) -> str:
    """حجم مقروء. لو ``unit`` اتحددت، الرقم بيتحول لنفس الوحدة دي.

    السبب: لو المجموع بالكيلو والصفوف فيها «بايت»، المستخدم مش هيقدر يجمعهم
    في دماغه وهيشك في الرقم. كل الصفوف بتتعرض بوحدة المجموع.
    """
    def fmt(value: float, power: int) -> str:
        if power == 0:
            return ar(f"{int(value)}") + " بايت"
        return ar(f"{value:.1f}".replace(".", "٫")) + " " + _UNITS[power]

    if unit and unit in _UNITS:
        power = _UNITS.index(unit)
        return fmt(float(n) / (1024 ** power), power)
    i = _unit_index(n)
    return fmt(float(n) / (1024 ** i), i)


def preview(items: list[dict], *, in_use: set[str] | None = None,
            in_use_known: bool = True) -> dict:
    """اللي هيتعرض قبل أي حذف: قايمة + مجموع المساحة اللي هتتحرر.

    ``in_use`` = مسارات الموديلات الشغالة دلوقتي. دي بتتعرض بعلامة واضحة
    وعمرها ما بتتعلم افتراضيًا، والسيرفر بيرفض حذفها كمان.
    """
    total = sum(int(i.get("size") or 0) for i in items)
    in_use = {str(Path(p)).lower() for p in (in_use or set())}
    source_ar = {"wakili": "وكيلي", "ollama": "Ollama", "lmstudio": "LM Studio",
                 "huggingface": "كاش Hugging Face"}
    total_unit = _UNITS[_unit_index(total)]
    power = _UNITS.index(total_unit)

    def shown_value(n: float) -> float:
        """الرقم اللي هيتعرض فعلًا (بنفس وحدة المجموع ودقته)."""
        value = float(n) / (1024 ** power)
        return float(int(value)) if power == 0 else round(value, 1)

    rows = []
    for item in items:
        try:
            key = str(Path(str(item.get("path") or "")).resolve()).lower()
        except OSError:
            key = str(item.get("path") or "").lower()
        busy = key in in_use
        rows.append(dict(
            item,
            in_use=busy,
            # لو مش عارفين الشغال، مفيش صف يتعلم — الحذف كله مقفول.
            selectable=bool(in_use_known) and not busy,
            size_text=human(int(item.get("size") or 0), total_unit),
            source_text=source_ar.get(str(item.get("source")), str(item.get("source"))),
            kind_text="ناقص" if item.get("partial") else "موديل كامل",
            when=when_text(int(item.get("mtime") or 0)),
            in_use_text=("مستخدم دلوقتي — البرنامج شغال بيه" if busy else
                         ("" if in_use_known else
                          "مش متأكد إن ده الموديل الشغال — الحذف مقفول"))))
    # الشغال الأول عشان يبان، والباقي بالحجم
    rows.sort(key=lambda r: (not r["in_use"], -int(r.get("size") or 0)))
    # المجموع المعروض = مجموع الأرقام المعروضة بالظبط (تقريب موحّد)،
    # عشان العنوان ما يقولش رقم والصفوف تقول رقم تاني.
    shown_total = round(sum(shown_value(i.get("size") or 0) for i in rows),
                        0 if power == 0 else 1)
    return {"count": len(rows), "total_bytes": total,
            "in_use_known": bool(in_use_known),
            "blocked_note": ("" if in_use_known else
                             "مش قادر أتأكد من الموديل اللي البرنامج شغال بيه "
                             "دلوقتي، فالحذف متوقف. جرّب تاني بعد ما المحرك يرد."),
            "total_text": (ar(f"{int(shown_total)} بايت") if power == 0
                           else ar(f"{shown_total:.1f}".replace(".", "٫")) + " " + total_unit),
            "total_unit": total_unit,
            "items": rows,
            "confirm_line": CONFIRM_LINE,
            "note": ("مفيش حاجة بتتحذف قبل ما توافق. الحذف بيروح لسلة المحذوفات "
                     "لو ممكن، وكل عملية بتتسجل.")}


class CleanupError(RuntimeError):
    pass


def _append_log(models_dir: Path, row: dict, journal) -> None:
    try:
        with _log_path(models_dir).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass
    if journal is not None:
        try:
            journal.append(json.dumps(row, ensure_ascii=False))
        except Exception:                      # noqa: BLE001 — السجل المحلي كفاية
            pass


def _log_path(models_dir: Path) -> Path:
    return Path(models_dir) / "cleanup-log.jsonl"


def _to_recycle_bin(path: Path) -> bool:
    """سلة المحذوفات على ويندوز. لو مش متاح، بيرجع False ونستخدم _trash."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                        ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                        ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p),
                        ("lpszProgressTitle", wintypes.LPCWSTR)]

        FO_DELETE = 3
        FOF_ALLOWUNDO = 0x0040
        FOF_NOCONFIRMATION = 0x0010
        FOF_SILENT = 0x0004
        FOF_NOERRORUI = 0x0400
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = str(path) + "\0\0"
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return res == 0 and not path.exists()
    except Exception:                          # noqa: BLE001 — بنرجع لـ_trash
        return False


def ollama_names(roots: list[Path]) -> dict[str, str]:
    """خريطة blob → اسم الموديل في أولاما، من الـmanifest نفسه.

    موديل أولاما مش ملف واحد: البلوبس + manifest بيشاور عليها. مسح البلوب
    لوحده بيسيب manifest بيشاور على حاجة مش موجودة، فأولاما بعدها بترمي خطأ.
    عشان كده بنشيل بـ``ollama rm <name>`` والاسم بنجيبه من هنا.
    """
    names: dict[str, str] = {}
    for root in roots:
        root = Path(root)
        man = root / "manifests"
        if not man.is_dir():
            continue
        for current, _dirs, files in os.walk(man, onerror=lambda e: None):
            for name in files:
                path = Path(current) / name
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                rel = path.relative_to(man).parts
                if len(rel) < 2:
                    continue
                model, tag = rel[-2], rel[-1]
                label = f"{model}:{tag}"
                for layer in (data.get("layers") or []):
                    digest = str(layer.get("digest") or "")
                    if digest.startswith("sha256:"):
                        names["sha256-" + digest.split(":", 1)[1]] = label
    return names


def ollama_bin() -> str | None:
    return shutil.which("ollama")


def remove(items: list[dict], allowed: list[dict], *, confirm: str,
           models_dir: Path, journal: Path | None = None,
           in_use: set[str] | None = None,
           in_use_known: bool = True,
           roots: list[Path] | None = None) -> dict:
    """بيحذف **بس** العناصر اللي في قايمة العرض، وبسطر التأكيد الصح."""
    if str(confirm or "").strip() != CONFIRM_LINE:
        raise CleanupError("الحذف محتاج موافقة صريحة: اكتب السطر المطلوب بالحرف.")
    if not in_use_known:
        # «مش معروف» غير «مفيش»: لو مش عارفين الشغال، منحذفش خالص.
        raise CleanupError("مش قادر أتأكد من الموديل الشغال دلوقتي، "
                           "فالحذف متوقف لحمايته. جرّب تاني بعد ما المحرك يرد.")
    allowed_paths = {str(Path(a["path"]).resolve()).lower() for a in allowed}
    busy_paths = {str(Path(p).resolve()).lower() for p in (in_use or set())}
    o_names = ollama_names(list(roots or []))
    o_bin = ollama_bin()
    models_dir = Path(models_dir)
    models_dir.mkdir(parents=True, exist_ok=True)
    trash = models_dir / "_trash" / time.strftime("%Y%m%d-%H%M%S")
    done, skipped = [], []
    for item in items:
        path = Path(str(item.get("path") or ""))
        try:
            key = str(path.resolve()).lower()
        except OSError:
            skipped.append({"path": str(path), "why": "مسار مش مقروء"})
            continue
        if key not in allowed_paths:
            skipped.append({"path": str(path), "why": "مش من قايمة الموديلات المكشوفة"})
            continue
        if not path.is_file() or not _is_model_file(path):
            skipped.append({"path": str(path), "why": "مش ملف موديل"})
            continue
        if key in busy_paths:
            skipped.append({"path": str(path),
                            "why": "ده الموديل الشغال — البرنامج بيستخدمه دلوقتي"})
            continue
        size = path.stat().st_size
        # موديل أولاما بيتشال بأمر أولاما نفسه، مش بمسح البلوب.
        if str(item.get("source") or "") == "ollama":
            label = o_names.get(path.name)
            if not o_bin or not label:
                skipped.append({"path": str(path),
                                "why": ("مش قادر أشيل موديلات أولاما، أولاما مش متاح"
                                        if not o_bin else
                                        "مش لاقي اسم الموديل في manifest أولاما")})
                continue
            try:
                proc = subprocess.run([o_bin, "rm", label], capture_output=True,
                                      text=True, timeout=120)
            except (OSError, subprocess.SubprocessError) as exc:
                skipped.append({"path": str(path), "why": f"أولاما رفض: {exc}"})
                continue
            if proc.returncode != 0:
                skipped.append({"path": str(path),
                                "why": "أولاما رفض الحذف: "
                                       + (proc.stderr or proc.stdout or "").strip()[:200]})
                continue
            row = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "path": str(path),
                   "size": size, "moved_to": f"ollama rm {label}", "source": "ollama"}
            done.append(row)
            _append_log(models_dir, row, journal)
            continue
        where = "recycle"
        if not _to_recycle_bin(path):
            try:
                trash.mkdir(parents=True, exist_ok=True)
                target = trash / path.name
                n = 1
                while target.exists():
                    target = trash / f"{path.stem}-{n}{path.suffix}"
                    n += 1
                shutil.move(str(path), str(target))
                where = str(target)
            except OSError as exc:
                skipped.append({"path": str(path), "why": f"مش قادر أنقله: {exc}"})
                continue
        row = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "path": str(path),
               "size": size, "moved_to": where, "source": item.get("source")}
        done.append(row)
        _append_log(models_dir, row, journal)
    freed = sum(int(r["size"]) for r in done)
    return {"removed": done, "skipped": skipped, "freed_bytes": freed,
            "freed_text": human(freed), "count": len(done),
            "reply": (ar(f"اتحذف {len(done)} موديل، والمساحة اللي اتحررت {human(freed)}.")
                      + (ar(f" {len(skipped)} عنصر ماتحذفش.") if skipped else ""))}
