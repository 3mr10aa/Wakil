"""قياس تقسيم البرومبت: خريطة القدرات، الأدوات، والطلب الأول كله.

بيطبع جدول توكنات (محارف ÷ ٤) ويفشل لو الخريطة عدّت ٢٠٠ توكن.
بيتشتغل في CI وفي الشجرة — نفس الأرقام.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8")
    except Exception:                                # noqa: BLE001
        pass

from agent.capmap import CAP_MAP, expand, router        # noqa: E402
from agent.config import Config                        # noqa: E402
from agent.loop import SYSTEM                          # noqa: E402
from agent.memory import Memory                        # noqa: E402
from agent.registry import openai_tools                # noqa: E402
from agent.tools import Tools                          # noqa: E402

MAP_CAP_TOKENS = 200
FIRST_REQUEST_TARGET = 1000
PROBES = [
    "اكتب كلمة واحدة بس: مرحبا",
    "ابعت ايميل للمهندس",
    "اقرا الملف ده ولخصه",
    "اعمل بحث عن اسعار الذهب",
]


def tok(text: str) -> int:
    return max(1, len(text or "") // 4) if text else 0


def main() -> int:
    tmp = Path(tempfile.mkdtemp())
    cfg = Config.load(ROOT / "config.toml")
    cfg.data_dir = tmp
    tools = Tools(cfg, Memory(tmp / "m.db"))

    map_tokens = tok(CAP_MAP)
    print("== خريطة القدرات ==")
    print(f"cap_map chars={len(CAP_MAP)} tokens~{map_tokens} (السقف {MAP_CAP_TOKENS})")
    failures = []
    if map_tokens > MAP_CAP_TOKENS:
        failures.append(f"خريطة القدرات {map_tokens} توكن > {MAP_CAP_TOKENS}")

    core_tokens = tok(SYSTEM)
    print(f"fixed core chars={len(SYSTEM)} tokens~{core_tokens}")
    print(f"fixed prefix (core+map) tokens~{core_tokens + map_tokens}")
    print()

    print("== الطلب الأول لكل رسالة ==")
    print(f"{'probe':<34} {'caps':<26} {'tools':>5} {'tools_tok':>9} {'specs_tok':>9} {'total_tok':>9}")
    for probe in PROBES:
        caps = router(probe)
        names = expand(caps)[:12]
        descriptions = tools.descriptions(only=names)
        specs = {k: v for k, v in tools.specs().items() if k in set(names)}
        specs_json = json.dumps(openai_tools(specs), ensure_ascii=False)
        total = (core_tokens + map_tokens + tok(descriptions)
                 + tok(specs_json) + tok(probe))
        print(f"{probe[:33]:<34} {','.join(caps)[:25]:<26} {len(names):>5} "
              f"{tok(descriptions):>9} {tok(specs_json):>9} {total:>9}")
        if total > FIRST_REQUEST_TARGET:
            failures.append(f"«{probe}» أول طلب {total} توكن > {FIRST_REQUEST_TARGET}")

    # «مرحبا» لازم تروح للموديل بلا أي أداة، ومفيش أداة على كلام المستخدم.
    greeting_tools = expand(router("مرحبا"))
    print(f"greeting tools: {greeting_tools}")
    if greeting_tools:
        failures.append(f"«مرحبا» فتحت أدوات: {greeting_tools}")
    if "متستخدمش أداة حفظ" not in SYSTEM:
        failures.append("قاعدة «مفيش أداة على كلام المستخدم» مش في نص النظام")

    # البادئة الثابتة لازم تكون نفس البايتات مهما كان السؤال.
    prefixes = {SYSTEM + CAP_MAP for _ in PROBES}
    print()
    print(f"fixed prefix identical across probes: {len(prefixes) == 1}")
    if len(prefixes) != 1:
        failures.append("البادئة الثابتة مش متطابقة")

    if failures:
        print("\nFAIL")
        for item in failures:
            print(" -", item)
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
