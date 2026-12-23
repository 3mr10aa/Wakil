"""Proof that the in-app model download resumes and reports real progress.

Not a full 4.68 GB download (that is Amr's machine, over his connection). This
runs the real gguf_fetch.fetch against the real Hugging Face URL for the agreed
model, stops after a few seconds, then runs it again and checks that the second
attempt starts from the bytes already on disk (HTTP Range), not from zero.
"""
import sys, time, os, shutil
from pathlib import Path
import tomli
sys.modules.setdefault("tomllib", tomli)
ROOT = "/workspace/wakil/wakil-0.0.4"
sys.path.insert(0, ROOT)

from agent import gguf_fetch

KEY = "qwen2.5-7b-instruct-abliterated-q4_k_m"
spec = gguf_fetch.MODELS[KEY]
out = Path("/tmp/dl-test")
shutil.rmtree(out, ignore_errors=True)
out.mkdir(parents=True)

print("url", spec.url)
print("expected_bytes", spec.approx_bytes)
print("expected_sha256", spec.sha256)

BUDGET = float(os.environ.get("BUDGET", "35"))

def run(tag, budget):
    seen = {"first": None, "last": 0, "n": 0}
    t0 = time.time()
    def progress(done, total):
        seen["n"] += 1
        if seen["first"] is None:
            seen["first"] = (done, total)
        seen["last"] = done
        if time.time() - t0 > budget:
            raise TimeoutError("budget reached (test stops here on purpose)")
    try:
        gguf_fetch.fetch(KEY, out, progress=progress, max_retries=1)
        print(tag, "finished (unexpected for a 4.68GB file)")
    except BaseException as exc:
        print(tag, "stopped:", type(exc).__name__, str(exc)[:120])
    part = out / (spec.filename + ".part")
    size = part.stat().st_size if part.is_file() else -1
    print(tag, "callbacks:", seen["n"], "first:", seen["first"], "last:", seen["last"],
          "part_bytes:", size, "seconds:", round(time.time() - t0, 1))
    return size, seen["first"]

s1, first1 = run("attempt1", BUDGET)
print("---- resume ----")
s2, first2 = run("attempt2", 15)
print("RESULT part_after_1:", s1, "part_after_2:", s2)
print("resume_started_at:", first2[0] if first2 else None,
      "grew:", (s2 > s1) if (s1 > 0 and s2 > 0) else False)
shutil.rmtree(out, ignore_errors=True)
print("cleaned up")
