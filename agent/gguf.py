"""قراءة هيدر GGUF: المعمارية والاسم ونوع التكميم، من غير تحميل الملف كله.

ليه: ملف موديل محطوط بإيده في مجلد الموديلات كان بيظهر باسمه وحجمه وبس،
والمستخدم مش عارف هو إيه. الهيدر فيه الإجابة، وقارئه عشرين سطر.

الحدود بصراحة: بنقرا أول ٤ ميجا بس، وبنرجّع اللي فهمناه. الملف التالف أو
المقطوع بيرجع `ok=False` بسبب مكتوب — مش تخمين.
"""
from __future__ import annotations

import struct
from pathlib import Path

MAGIC = b"GGUF"

#: أنواع التنسور في ggml — اللي بيتكتب على الشاشة هو نوع التكميم.
GGML_TYPES = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 6: "Q5_0", 7: "Q5_1",
    8: "Q8_0", 9: "Q8_1", 10: "Q2_K", 11: "Q3_K", 12: "Q4_K", 13: "Q5_K",
    14: "Q6_K", 15: "Q8_K", 16: "IQ2_XXS", 17: "IQ2_XS", 18: "IQ3_XXS",
    19: "IQ1_S", 20: "IQ4_NL", 21: "IQ3_S", 22: "IQ2_S", 23: "IQ4_XS",
    24: "I8", 25: "I16", 26: "I32", 27: "I64", 28: "F64", 29: "IQ1_M",
    30: "BF16",
}

#: أنواع قيم الميتاداتا في GGUF.
_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise ValueError("الملف مقطوع")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.take(8))[0]

    def string(self) -> str:
        length = self.u64()
        if length > 1_000_000:
            raise ValueError("نص أطول من المعقول")
        return self.take(int(length)).decode("utf-8", "replace")

    def skip_value(self, kind: int) -> None:
        if kind == 8:                     # string
            self.string()
            return
        if kind == 9:                     # array
            item_kind = self.u32()
            count = self.u64()
            if count > 1_000_000:
                raise ValueError("مصفوفة أطول من المعقول")
            if item_kind in _SIZES:
                self.take(int(count) * _SIZES[item_kind])
            else:
                for _ in range(int(count)):
                    self.skip_value(item_kind)
            return
        size = _SIZES.get(kind)
        if size is None:
            raise ValueError("نوع قيمة غير معروف")
        self.take(size)


def read_header(path: str | Path, max_bytes: int = 4 * 1024 * 1024) -> dict:
    """{'ok':True,'architecture','name','quant','tensors','version'} أو سبب."""
    path = Path(path)
    try:
        with open(path, "rb") as handle:
            data = handle.read(max_bytes)
    except OSError as exc:
        return {"ok": False, "reason": f"مش قادر أقرا الملف: {exc}"}
    if len(data) < 24 or data[:4] != MAGIC:
        return {"ok": False, "reason": "مش ملف GGUF (البصمة الأولى مختلفة)"}
    reader = _Reader(data)
    reader.take(4)
    try:
        version = reader.u32()
        tensor_count = reader.u64()
        kv_count = reader.u64()
        info = {"version": version, "architecture": "", "name": "",
                "tensors": int(tensor_count)}
        for _ in range(int(kv_count)):
            key = reader.string()
            kind = reader.u32()
            if kind == 8 and key in ("general.architecture", "general.name"):
                value = reader.string()
                info["architecture" if key.endswith("architecture") else "name"] = value
            else:
                reader.skip_value(kind)
        counts: dict[int, int] = {}
        for _ in range(min(int(tensor_count), 4096)):
            reader.string()               # اسم التنسور
            dims = reader.u32()
            reader.take(int(dims) * 8)    # أبعاد
            kind = reader.u32()
            reader.u64()                  # offset
            counts[kind] = counts.get(kind, 0) + 1
        if counts:
            main = max(counts.items(), key=lambda item: item[1])[0]
            info["quant"] = GGML_TYPES.get(main, f"نوع {main}")
        else:
            info["quant"] = ""
        info["ok"] = True
        return info
    except (ValueError, struct.error) as exc:
        return {"ok": False, "reason": f"الهيدر مش مقروء: {exc}"}


def describe(info: dict) -> str:
    """سطر عربي قصير للشاشة."""
    if not info or not info.get("ok"):
        return "مش قادر أقرا هيدر GGUF"
    bits = []
    if info.get("architecture"):
        bits.append("معمارية " + str(info["architecture"]))
    if info.get("quant"):
        bits.append("تكميم " + str(info["quant"]))
    if info.get("name"):
        bits.append(str(info["name"]))
    return " · ".join(bits) or "GGUF مقروء"


# ── تخطيط الملف: عدد الطبقات وحجم الطبقة من الهيدر نفسه ──────────────────
#: لكل نوع تكميم: (عدد العناصر في البلوك، عدد البايتات في البلوك).
#: من غير الجدول ده مستحيل نعرف حجم التنسور من أبعاده.
BLOCK = {
    0: (1, 4), 1: (1, 2), 2: (32, 18), 3: (32, 20), 6: (32, 22), 7: (32, 24),
    8: (32, 34), 9: (32, 36), 10: (256, 84), 11: (256, 110), 12: (256, 144),
    13: (256, 176), 14: (256, 210), 15: (256, 292), 16: (256, 66), 17: (256, 74),
    18: (256, 98), 19: (256, 50), 20: (32, 18), 21: (256, 110), 22: (256, 82),
    23: (256, 136), 24: (1, 1), 25: (1, 2), 26: (1, 4), 27: (1, 8), 28: (1, 8),
    29: (256, 56), 30: (1, 2),
}

#: مفاتيح الميتاداتا اللي بتفرق في حساب التوزيع.
_WANT = ("block_count", "embedding_length", "attention.head_count",
         "attention.head_count_kv", "attention.key_length",
         "attention.value_length", "context_length", "expert_count")


def _tensor_bytes(dims: list[int], kind: int) -> int:
    elems = 1
    for d in dims:
        elems *= int(d)
    block_elems, block_bytes = BLOCK.get(kind, (1, 0))
    if block_elems <= 0:
        return 0
    return (elems + block_elems - 1) // block_elems * block_bytes


def read_layout(path: str | Path, max_bytes: int = 64 * 1024 * 1024) -> dict:
    """{'ok', 'block_count', 'layer_bytes', 'other_bytes', 'total_bytes', 'meta'}.

    بيقرا أسماء وأبعاد وأنواع التنسورات من الهيدر (مش من الملف كله)، ويحسب
    حجم كل تنسور بجدول البلوكات. الأرقام دي هي أساس التوزيع — مش تخمين.
    """
    path = Path(path)
    try:
        with open(path, "rb") as handle:
            data = handle.read(max_bytes)
        size = path.stat().st_size
    except OSError as exc:
        return {"ok": False, "reason": f"مش قادر أقرا الملف: {exc}"}
    if len(data) < 24 or data[:4] != MAGIC:
        return {"ok": False, "reason": "مش ملف GGUF"}
    r = _Reader(data)
    r.take(4)
    try:
        r.u32()
        tensor_count = int(r.u64())
        kv_count = int(r.u64())
        meta: dict = {}
        for _ in range(kv_count):
            key = r.string()
            kind = r.u32()
            short = key.split(".")[-1]
            wanted = short in _WANT or key in _WANT or any(
                key.endswith(w) for w in _WANT)
            if kind in (4, 5, 10, 11, 12) and wanted:              # أعداد
                raw = r.take(_SIZES[kind])
                meta[short] = struct.unpack({4: "<I", 5: "<i", 10: "<Q", 11: "<q", 12: "<d"}[kind], raw)[0]
            elif kind == 8 and key == "general.architecture":
                meta["architecture"] = r.string()
            else:
                r.skip_value(kind)
        layer_bytes = 0
        other_bytes = 0
        counts: dict[int, int] = {}
        for _ in range(tensor_count):
            name = r.string()
            ndims = int(r.u32())
            dims = [struct.unpack("<Q", r.take(8))[0] for _ in range(ndims)]
            kind = int(r.u32())
            r.u64()
            nb = _tensor_bytes(dims, kind)
            counts[kind] = counts.get(kind, 0) + 1
            if ".blk." in name or "blk." in name:
                layer_bytes += nb
            else:
                other_bytes += nb
        blocks = int(meta.get("block_count") or 0)
        per_layer = (layer_bytes // blocks) if blocks else 0
        main = max(counts.items(), key=lambda kv: kv[1])[0] if counts else 0
        return {"ok": True, "block_count": blocks,
                "layer_bytes": per_layer, "other_bytes": other_bytes,
                "total_bytes": layer_bytes + other_bytes, "file_bytes": size,
                "quant": GGML_TYPES.get(main, ""), "meta": meta}
    except (ValueError, struct.error, KeyError) as exc:
        return {"ok": False, "reason": f"التخطيط مش مقروء: {exc}"}
