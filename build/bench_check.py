"""اختبار آلة الحالة للقياس: بينادي llama-bench، بيقرا الجدول، بيحفظ، وبيختار.

بيستخدم ملف تنفيذي وهمي مكان llama-bench.exe بيطبع نفس شكل مخرج llama-bench
الحقيقي — عشان المسار كله (subprocess → parse → save → best) يتجرّب بلا
الحاجة لمحرك ويندوز.
"""
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, "/workspace/wakil/wakil-0.0.4")
from agent import bench  # noqa: E402

root = Path(tempfile.mkdtemp(prefix="bench-"))
eng = root / "engine"
models = eng / "models"
models.mkdir(parents=True)
(models / "test-model.gguf").write_bytes(b"x" * 4096)

fake = eng / "llama-bench.exe"
fake.write_text(
    "#!/bin/sh\n"
    "case \"$*\" in\n"
    "  *'-ngl 0'*) TG=7.18; PP=41.23; NGL=0 ;;\n"
    "  *'-ngl 99'*) TG=9.10; PP=52.00; NGL=99 ;;\n"
    "  *) TG=1.00; PP=1.00; NGL=0 ;;\n"
    "esac\n"
    "echo '| model | size | params | backend | ngl | threads | fa | test | t/s |'\n"
    "echo '| --- | ---: | ---: | --- | ---: | ---: | --: | ---: | ---: |'\n"
    "echo \"| test | 4.36 GiB | 7.62 B | CPU | $NGL | 3 | 1 | pp64 | $PP ± 0.10 |\"\n"
    "echo \"| test | 4.36 GiB | 7.62 B | CPU | $NGL | 3 | 1 | tg32 | $TG ± 0.10 |\"\n",
    encoding="utf-8")
fake.chmod(fake.stat().st_mode | stat.S_IEXEC)

bench.start(root, models)
for _ in range(50):
    st = bench.state()
    if st["state"] in ("done", "error"):
        break
    time.sleep(0.1)
st = bench.state()
print("state:", st["state"], "error:", st.get("error"))
for r in st.get("results", []):
    print(f"  {r['key']}: tg={r.get('tg')} pp={r.get('pp')} ngl={r.get('ngl')}")
print("best:", (st.get("best") or {}).get("key"), (st.get("best") or {}).get("tg"))

saved = bench.saved(root)
print("saved_file:", bool(saved), "path:", bench.bench_path(root).name)
print("best_ngl:", bench.best_ngl(root))

ok = (st["state"] == "done"
      and (st.get("best") or {}).get("key") == "gpu_all"
      and saved is not None
      and bench.best_ngl(root) == 99)
print("RESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
