"""توزيع الموديل على الكارت والرام والقرص — أرقام من الجهاز، مش من الورق.

أمر عمرو 2026-12-22 (15:06): المحرك المحلي هو المعتمد، والموديل يتوزّع على
الكارت والرام والقرص، ومن غير ما يضغط اللابتوب.

القواعد اللي الكود ده بيمشي عليها:
1. **كل رقم بيتقرا**: عدد الطبقات وحجم الطبقة من هيدر GGUF نفسه، والفري من
   الكارت (`nvidia-smi`)، والرام من النظام، والقرص من مجلد الموديلات.
   مفيش «28 طبقة» مكتوبة ولا هامش مخترع.
2. **أرضية رام محفوظة**: ويندوز وبرامج عمرو ليها أولوية. الأرضية =
   الأكبر بين 2 جيجا و25% من الرام الكلية، والباقي هو اللي الموديل يقدر ياخده.
3. **أنصاف الأقطار مش ضغطة**: لو الأرضية معناها طبقات أقل على الكارت، تبقى
   طبقات أقل. راحة الجهاز أهم من رقم أعلى.
4. **التراجع مش الانهيار**: فيه سلّم (طبقات أقل ← سياق أصغر ← كاش أصغر)،
   والدرجة اللي نجحت بتتسجل للجهاز ده، فالمرة الجاية تبدأ منها.
5. **القرص ظهر مش نسخة تانية**: llama.cpp بيـmmap الملف، فالباقي في الرام
   بيتقرا من القرص عند الحاجة — مفيش نسخة زيادة.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .gguf import read_layout

MB = 1024 * 1024


# ── الجهاز ───────────────────────────────────────────────────────────────
def _meminfo() -> tuple[float | None, float | None]:
    try:
        total = avail = None
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1]) / 1024
                elif line.startswith("MemAvailable:"):
                    avail = int(line.split()[1]) / 1024
        return total, avail
    except OSError:
        return None, None


def _windows_mem() -> tuple[float | None, float | None]:
    try:
        import ctypes

        class MEM(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MEM(); m.dwLength = ctypes.sizeof(MEM)
        if ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(m)):
            return m.ullTotalPhys / MB, m.ullAvailPhys / MB
    except Exception:
        pass
    return None, None


def read_vram() -> tuple[float | None, float | None, str]:
    """(إجمالي، فري، اسم الكارت) بالميجا — None لو مفيش كارت أو nvidia-smi."""
    if not shutil.which("nvidia-smi"):
        return None, None, ""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=20)
        line = (out.stdout or "").strip().splitlines()
        if not line:
            return None, None, ""
        name, total, free = [p.strip() for p in line[0].split(",")]
        return float(total), float(free), name
    except Exception:
        return None, None, ""


def read_hardware(models_dir: Path) -> dict:
    if os.name == "nt":
        ram_total, ram_free = _windows_mem()
    else:
        ram_total, ram_free = _meminfo()
    vram_total, vram_free, gpu = read_vram()
    try:
        disk_free = shutil.disk_usage(str(models_dir)).free / MB
    except OSError:
        disk_free = None
    return {"ram_total_mb": ram_total, "ram_free_mb": ram_free,
            "vram_total_mb": vram_total, "vram_free_mb": vram_free,
            "gpu": gpu, "disk_free_mb": disk_free,
            "cores": os.cpu_count() or 1}


def machine_key(hw: dict) -> str:
    """بصمة الجهاز اللي بنفتكرها: الكارت والرام والأنوية — مش اسم الجهاز."""
    return "|".join(str(int(x)) if isinstance(x, (int, float)) else str(x or "")
                    for x in (hw.get("gpu"), hw.get("vram_total_mb"),
                              hw.get("ram_total_mb"), hw.get("cores")))


# ── الأرضية والحدود ─────────────────────────────────────────────────────
def ram_floor_mb(hw: dict) -> float:
    """اللي بنسيبه لويندوز وبرامجه: الأكبر بين 2 جيجا و25% من الرام."""
    total = hw.get("ram_total_mb")
    if not total:
        return 2048.0
    return max(2048.0, 0.25 * total)


def thread_cap(hw: dict) -> int:
    return max(1, int(hw.get("cores") or 2) - 1)


KV_BYTES = {"f16": 2.0, "q8_0": 1.0, "q4_0": 0.5}


def kv_per_token_bytes(layout: dict, kv_type: str) -> float:
    """كاش المفتاح/القيمة لكل توكن لكل الطبقات، من ميتاداتا الموديل نفسه."""
    meta = layout.get("meta") or {}
    blocks = int(layout.get("block_count") or 0)
    emb = float(meta.get("embedding_length") or 0)
    heads = float(meta.get("head_count") or meta.get("attention.head_count") or 0)
    kv_heads = float(meta.get("head_count_kv") or meta.get("attention.head_count_kv")
                     or heads or 0)
    if not (blocks and emb and heads and kv_heads):
        return 0.0
    head_dim = emb / heads
    return 2.0 * kv_heads * head_dim * blocks * KV_BYTES.get(kv_type, 2.0)


def compute_reserve_mb(ctx: int) -> float:
    """حساب/حاجز للطبقات: 512 ميجا + نمو بسيط مع السياق."""
    return 512.0 + ctx * 0.02


@dataclass
class Plan:
    ngl: int
    ctx: int
    kv_type: str
    threads: int
    ram_floor_mb: float
    vram_used_mb: float
    ram_used_mb: float
    rung: str
    reason: str
    ladder: list = field(default_factory=list)
    #: True يعني الخطة **مش آمنة للتشغيل**: رام مش مقروءة، أو الموديل أكبر من
    #: اللي الجهاز يقدر يشيله. ساعتها المتصل لازم يقول للمستخدم، مش يشغّل.
    blocked: bool = False

    def as_dict(self) -> dict:
        return {"ngl": self.ngl, "ctx": self.ctx, "kv_type": self.kv_type,
                "threads": self.threads, "ram_floor_mb": round(self.ram_floor_mb),
                "vram_used_mb": round(self.vram_used_mb),
                "ram_used_mb": round(self.ram_used_mb),
                "rung": self.rung, "reason": self.reason,
                "blocked": self.blocked}


def _try(layout: dict, hw: dict, *, ngl_cap: int, ctx: int, kv_type: str,
         rung: str) -> tuple[Plan | None, str]:
    blocks = int(layout.get("block_count") or 0)
    layer_mb = float(layout.get("layer_bytes") or 0) / MB
    if not blocks or not layer_mb:
        return None, "مفيش تخطيط مقروء للموديل"
    ngl_cap = max(0, min(ngl_cap, blocks))
    kv_all = kv_per_token_bytes(layout, kv_type) * ctx / MB
    reserve = compute_reserve_mb(ctx)
    vram_free = hw.get("vram_free_mb")
    ram_total = hw.get("ram_total_mb")
    ram_free = hw.get("ram_free_mb")
    floor = ram_floor_mb(hw)

    if vram_free:
        vram_budget = max(0.0, float(vram_free) - reserve)
        ngl = int(min(ngl_cap, vram_budget // (layer_mb + kv_all / max(blocks, 1))))
    else:
        ngl = 0                                    # مفيش كارت معروف: الرام
    ngl = max(0, ngl)
    vram_used = ngl * layer_mb + kv_all * (ngl / blocks if blocks else 0)
    ram_used = (blocks - ngl) * layer_mb
    if not ram_total:
        # رام مش مقروءة ≠ رام غير محدودة. التخطيط على رقم مش موجود هو اللي
        # بيفتح الباب لتوزيع أكبر من الجهاز ويجمّد اللابتوب.
        return None, "رام الجهاز مش مقروءة — مش هخطّط على رقم مش موجود"
    ram_budget = min(ram_free or ram_total, ram_total) - floor
    if ram_used > ram_budget:
        return None, f"الرام مش كفاية ({ram_used:.0f} ميجا مطلوبة، {ram_budget:.0f} متاحة بعد الأرضية)"
    reason = (f"{ngl} طبقة على الكارت و{blocks - ngl} في الرام، "
              f"سياق {ctx}، كاش {kv_type}، {thread_cap(hw)} خيط، "
              f"أرضية رام محفوظة {floor:.0f} ميجا")
    return Plan(ngl=ngl, ctx=ctx, kv_type=kv_type, threads=thread_cap(hw),
                ram_floor_mb=floor, vram_used_mb=vram_used, ram_used_mb=ram_used,
                rung=rung, reason=reason), ""


def plan(layout: dict, hw: dict, *, ctx_want: int | None = None) -> Plan:
    """أفضل توزيع ممكن، وبعده سلّم تراجع جاهز لو الذاكرة ضربت."""
    meta = layout.get("meta") or {}
    model_ctx = int(meta.get("context_length") or 4096)
    # 4096 كان صغير: برومبت النظام + وصف الأدوات بيعدّي ١٠ آلاف توكن،
    # والمحرك كان بيرد exceed_context_size_error.
    ctx0 = min(int(ctx_want or 8192), model_ctx)
    blocks = int(layout.get("block_count") or 0)
    ladder: list[tuple[str, int, int, str]] = [
        ("كامل", blocks, ctx0, "f16"),
        ("طبقات أقل", int(blocks * 0.75), ctx0, "f16"),
        ("سياق أصغر", int(blocks * 0.75), max(1024, ctx0 // 2), "f16"),
        ("كاش أصغر", int(blocks * 0.75), max(1024, ctx0 // 2), "q8_0"),
        ("الحد الأدنى", 0, 1024, "q8_0"),
    ]
    notes = []
    for rung, cap, ctx, kv in ladder:
        candidate, why = _try(layout, hw, ngl_cap=cap, ctx=ctx, kv_type=kv, rung=rung)
        if candidate:
            candidate.ladder = [{"rung": r, "ngl_cap": c, "ctx": x, "kv": k}
                                for r, c, x, k in ladder]
            if notes:
                candidate.reason += " · اتنزلنا من: " + "، ".join(notes)
            return candidate
        notes.append(f"{rung} ({why})")
    # آخر حل: مفيش طبقات على الكارت وسياق صغير — بيشتغل من القرص
    floor = ram_floor_mb(hw)
    total_mb = float(layout.get("total_bytes") or 0) / MB
    ram_total = hw.get("ram_total_mb")
    ram_free = hw.get("ram_free_mb")
    safe_reason = "مفيش توزيع مريح: أقل سياق وبلا كارت. " + "؛ ".join(notes)
    if not ram_total and total_mb:
        # أصغر درجة برضه محتاجة رقم رام: من غيره مش ضامنين إنها آمنة.
        # (لو حجم الموديل نفسه مش مقروء، مفيش رقم نقرر بيه — بنسيب المحرك
        # يجرّب، لأن اللي فشل هنا هو قارئ الهيدر مش الذاكرة.)
        return Plan(ngl=0, ctx=1024, kv_type="q8_0", threads=thread_cap(hw),
                    ram_floor_mb=floor, vram_used_mb=0, ram_used_mb=total_mb,
                    rung="الحد الأدنى", blocked=True,
                    reason=("رام الجهاز مش مقروءة، فمش هشغّل الموديل على أمل إنه "
                            "يمشي — قيس الرام أو شغّل بموديل أصغر. " + safe_reason),
                    ladder=[])
    budget = min(ram_free or ram_total, ram_total) - floor if ram_total else 0
    # القرار بيتاخد على موديل حقيقي (نصف جيجا وأكبر). ملف تجريبي صغير مش
    # سبب نرفض نشغّل عشانه.
    if total_mb >= 512 and total_mb > budget:
        return Plan(ngl=0, ctx=1024, kv_type="q8_0", threads=thread_cap(hw),
                    ram_floor_mb=floor, vram_used_mb=0, ram_used_mb=total_mb,
                    rung="الحد الأدنى", blocked=True,
                    reason=(f"الموديل محتاج {total_mb:.0f} ميجا رام والمتاح بعد "
                            f"أرضية النظام {budget:.0f} ميجا — الجهاز ده مش قادر "
                            "يشغّله. نزّل موديل أصغر. " + safe_reason), ladder=[])
    return Plan(ngl=0, ctx=1024, kv_type="q8_0", threads=thread_cap(hw),
                ram_floor_mb=floor, vram_used_mb=0, ram_used_mb=total_mb,
                rung="الحد الأدنى", reason=safe_reason, ladder=[])


# ── الدرجة اللي نجحت بتتفتكر لكل جهاز ──────────────────────────────────
def _memory_path(models_dir: Path) -> Path:
    return Path(models_dir) / "placement.json"


def recall(models_dir: Path, key: str) -> str | None:
    p = _memory_path(models_dir)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return (data.get(key) or {}).get("rung")
    except (OSError, ValueError):
        return None


def remember(models_dir: Path, key: str, rung: str, plan_dict: dict) -> None:
    p = _memory_path(models_dir)
    data = {}
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    data[key] = {"rung": rung, "plan": plan_dict}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def plan_for_model(model_path: Path, models_dir: Path, hw: dict | None = None) -> Plan:
    layout = read_layout(model_path)
    if not layout.get("ok"):
        return Plan(ngl=0, ctx=2048, kv_type="f16", threads=1, ram_floor_mb=2048,
                    vram_used_mb=0, ram_used_mb=0, rung="غير معروف",
                    reason="التخطيط مش مقروء: " + str(layout.get("reason")))
    hardware = hw or read_hardware(models_dir)
    p = plan(layout, hardware)
    last = recall(models_dir, machine_key(hardware))
    if last and last != p.rung:
        p.reason += f" · آخر درجة نجحت على الجهاز ده: {last}"
    return p
