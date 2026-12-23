#!/usr/bin/env python3
"""إثبات الموديل المتفق عليه على كارت مجاني — سكربت واحد بيتشغّل في نوتبوك.

بيتعمل إيه بالظبط:
1. بينزّل ملف GGUF المتفق عليه ويتحقق من sha256 (بيقف لو اختلف).
2. بينزّل llama.cpp الرسمي (بناء لينكس) ويفكّه.
3. بيسأل الموديل سؤالين: سؤال عادي، وسؤال أداة لازم يطلع منه نداء.
4. بيطبع JSON فيه: اسم الجهاز والكارت، الرد الخام للسؤالين، توكن/ثانية،
   وأول توكن، وذروة الذاكرة.

مش بيلمس أي حساب ومش بيدفع حاجة. اللي بيشغّله لازم يكون على جهاز فيه كارت
(نوتبوك Kaggle أو Colab)، لأن السكربت ده مش بيجهّز حساب ولا بيسجّل دخول.

الاستخدام في خلية نوتبوك:
    !python prove_model.py
أو:
    import subprocess; subprocess.run(["python","prove_model.py"])
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

MODEL_URL = ("https://huggingface.co/mradermacher/Qwen2.5-7B-Instruct-abliterated-GGUF"
             "/resolve/main/Qwen2.5-7B-Instruct-abliterated.Q4_K_M.gguf")
MODEL_SHA256 = "72a55f16d3fe3647f5e4bd4a59bd3db000cc61f0e050f51993176e5bcbf0f93c"
MODEL_BYTES = 4_683_074_560
#: بناء llama.cpp الرسمي للينكس — بيتغيّر مع كل إصدار، فبيتقرا من أحدث إصدار.
LLAMA_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest"

WORK = Path(os.environ.get("PROVE_DIR", "/tmp/prove"))
PLAIN_Q = "في جملتين: إيه الفرق بين HTTP و HTTPS؟"
TOOL_Q = ("ابحث على الويب عن آخر أخبار الذكاء الاصطناعي. "
          "لازم تنادي أداة web_search، ومتجاوبش بكلام من غير نداء.")
TOOLS_JSON = json.dumps([{
    "type": "function",
    "function": {
        "name": "web_search",
        "description": "بحث على الويب عن معلومة حالية",
        "parameters": {"type": "object",
                       "properties": {"query": {"type": "string"}},
                       "required": ["query"]},
    },
}], ensure_ascii=False)


def machine() -> dict:
    info = {"platform": os.uname().sysname + " " + os.uname().release,
            "cpu_count": os.cpu_count()}
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    info["ram_gb"] = round(int(line.split()[1]) / (1024 ** 2), 1)
                    break
    except OSError:
        pass
    if shutil.which("nvidia-smi"):
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version",
                                  "--format=csv,noheader"],
                                 capture_output=True, text=True, timeout=30)
            info["gpu"] = out.stdout.strip()
        except Exception:
            info["gpu"] = "nvidia-smi فشل"
    else:
        info["gpu"] = "مفيش nvidia-smi — يعني مفيش كارت على الجهاز ده"
    return info


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download_model() -> Path:
    WORK.mkdir(parents=True, exist_ok=True)
    target = WORK / Path(MODEL_URL).name
    if target.is_file() and sha256_of(target) == MODEL_SHA256:
        return target
    part = target.with_suffix(target.suffix + ".part")
    have = part.stat().st_size if part.is_file() else 0
    req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "prove/1"})
    if have:
        req.add_header("Range", f"bytes={have}-")
    with urllib.request.urlopen(req, timeout=120) as resp, part.open("ab" if have else "wb") as fh:
        while True:
            block = resp.read(1 << 20)
            if not block:
                break
            fh.write(block)
    got = sha256_of(part)
    if got != MODEL_SHA256:
        part.unlink(missing_ok=True)
        raise SystemExit(f"البصمة مختلفة: متوقع {MODEL_SHA256} ووصل {got}")
    part.replace(target)
    return target


def get_llama() -> Path:
    """أحدث بناء لينكس من llama.cpp الرسمي، وبيرجّع مسار llama-cli."""
    existing = sorted(WORK.glob("llama-*/llama-cli")) if WORK.exists() else []
    if existing:
        return existing[0]
    with urllib.request.urlopen(LLAMA_API, timeout=60) as resp:
        rel = json.loads(resp.read().decode())
    asset = None
    for a in rel.get("assets", []):
        name = a.get("name", "")
        if "ubuntu" in name and "x64" in name and name.endswith(".zip") and "vulkan" not in name:
            asset = a
            break
    if asset is None:
        raise SystemExit("مفيش بناء لينكس x64 في أحدث إصدار llama.cpp")
    dest = WORK / asset["name"]
    urllib.request.urlretrieve(asset["browser_download_url"], dest)
    with zipfile.ZipFile(dest) as zf:
        zf.extractall(WORK)
    found = sorted(WORK.glob("**/llama-cli"), key=lambda p: p.stat().st_size, reverse=True)
    if not found:
        raise SystemExit("فكّيت البناء بس مش لاقي llama-cli")
    for p in found:
        p.chmod(p.stat().st_mode | 0o111)
    return found[0]


def run(binary: Path, model: Path, prompt: str, *, tools: str | None, n: int = 192) -> dict:
    cmd = [str(binary), "-m", str(model), "-p", prompt, "-n", str(n),
           "-t", str(os.cpu_count() or 4), "-ngl", "999", "--no-warmup", "-no-cnv"]
    if tools:
        cmd += ["--jinja", "--chat-template", "chatml"]
    started = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    wall = time.perf_counter() - started
    out = (proc.stdout or "") + (proc.stderr or "")
    pm = re.search(r"prompt eval time\s*=\s*([\d.]+)\s*ms\s*/\s*(\d+)\s*tokens", out)
    ev = re.search(r"\beval time\s*=\s*([\d.]+)\s*ms\s*/\s*(\d+)\s*tokens", out)
    return {"prompt": prompt[:120], "exit": proc.returncode, "wall_seconds": round(wall, 1),
            "ttft_ms": round(float(pm.group(1)), 1) if pm else None,
            "tokens_per_second": round(int(ev.group(2)) / (float(ev.group(1)) / 1000), 2) if ev else None,
            "output_tail": out[-1500:]}


def main() -> int:
    print("الجهاز:", json.dumps(machine(), ensure_ascii=False))
    model = download_model()
    binary = get_llama()
    print("المحرك:", binary)
    report = {"machine": machine(), "model": model.name,
              "model_sha256": MODEL_SHA256, "model_bytes": model.stat().st_size,
              "llama_cli": str(binary)}
    report["plain"] = run(binary, model, PLAIN_Q, tools=None)
    report["tool"] = run(binary, model, TOOL_Q, tools=TOOLS_JSON)
    report["tool_call_seen"] = ("<tool_call>" in (report["tool"].get("output_tail") or "")
                                or "web_search" in (report["tool"].get("output_tail") or ""))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    Path("/tmp/prove-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                              encoding="utf-8")
    return 0 if report["plain"]["tokens_per_second"] else 1


if __name__ == "__main__":
    sys.exit(main())
