#!/usr/bin/env python3
"""يجهّز محرك التطبيق من حمولة llama.cpp موثّقة بالبصمة.

الاستخدام:  python build/fetch_engine.py --zip <path> --root <app folder>
بيتحقق من sha256 قبل أي فك ضغط، وبعدين بيتأكد إن كل ملفات التشغيل موجودة.
لو البصمة مختلفة بيقف — مفيش «قريب كفاية».
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import zipfile
from pathlib import Path

#: llama.cpp b13604 (2026-12-22T11:45Z) — نسخة ويندوز CPU x64، من إصدارهم الرسمي.
EXPECTED_SHA256 = "89f4db246e2eae010b1edfa6d112f47371c656b8fc2f82fabb0f7a027d7f7f31"
#: اللي لازم يكون موجود بعد فك الضغط. غياب أي واحد = المحرك مش جاهز.
REQUIRED = ["llama-server.exe", "llama-server-impl.dll", "llama-common.dll",
            "llama.dll", "ggml.dll", "ggml-base.dll", "ggml-cpu-haswell.dll",
            "libomp.dll"]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", required=True)
    ap.add_argument("--root", default=".")
    args = ap.parse_args()
    zpath = Path(args.zip)
    if not zpath.is_file():
        print(f"مفيش الملف: {zpath}", file=sys.stderr)
        return 2
    digest = sha256(zpath)
    if digest != EXPECTED_SHA256:
        print(f"البصمة مختلفة.\n  متوقع: {EXPECTED_SHA256}\n  موجود: {digest}", file=sys.stderr)
        return 3
    engine = Path(args.root) / "engine"
    engine.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zpath) as zf:
        zf.extractall(engine)
    missing = [n for n in REQUIRED if not (engine / n).is_file()]
    if missing:
        print(f"ناقص بعد فك الضغط: {', '.join(missing)}", file=sys.stderr)
        return 4
    print(f"المحرك جاهز في {engine} ({len(list(engine.iterdir()))} ملف)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
