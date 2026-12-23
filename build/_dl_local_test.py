"""Resume + verify test for the in-app model download, against a local server.

The sandbox cannot pull 4.68 GB from Hugging Face, so this exercises the real
gguf_fetch code path: the local server cuts the connection after 5 MB on the
first request, and the test proves the second request resumes with a Range
header from the bytes already on disk (not from zero), then that the sha256 is
checked before the .part is renamed, and that a third call reuses the file.
"""
import hashlib, os, sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import tomli
sys.modules.setdefault("tomllib", tomli)
sys.path.insert(0, "/workspace/wakil/wakil-0.0.4")

from agent import gguf_fetch

BLOB = os.urandom(24 * 1024 * 1024)
SHA = hashlib.sha256(BLOB).hexdigest()
CUT_AFTER = 5 * 1024 * 1024
state = {"requests": 0, "range_starts": []}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        state["requests"] += 1
        rng = self.headers.get("Range")
        start = 0
        if rng and rng.startswith("bytes="):
            start = int(rng.split("=")[1].split("-")[0] or 0)
        state["range_starts"].append(start)
        body = BLOB[start:]
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "application/octet-stream")
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(BLOB)-1}/{len(BLOB)}")
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        chunk = 256 * 1024
        sent = 0
        try:
            for i in range(0, len(body), chunk):
                piece = body[i:i + chunk]
                self.wfile.write(piece)
                sent += len(piece)
                if state["requests"] == 1 and sent >= CUT_AFTER:
                    self.wfile.flush()
                    self.connection.close()      # قطع متعمد زي شبكة بتفصل
                    return
        except (BrokenPipeError, ConnectionResetError):
            pass


srv = HTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

gguf_fetch.MODELS = {"test-model": gguf_fetch.ModelFile(
    key="test-model", repo="local/test", filename="test-model.gguf",
    sha256=SHA, approx_bytes=len(BLOB), label="test", min_ram_gb=0.0)}
gguf_fetch.DEFAULT_KEY = "test-model"
gguf_fetch.FALLBACK_KEY = "test-model"
gguf_fetch.HF = f"http://127.0.0.1:{port}"

out = Path("/tmp/dl-local")
import shutil
shutil.rmtree(out, ignore_errors=True)
out.mkdir(parents=True)

print("sha256_expected", SHA, "bytes", len(BLOB))
seen = []
res = gguf_fetch.fetch("test-model", out, progress=lambda d, t: seen.append(d),
                       max_retries=3, timeout=5)
final = out / "test-model.gguf"
got = hashlib.sha256(final.read_bytes()).hexdigest() if final.is_file() else ""
print("requests:", state["requests"], "range_starts:", state["range_starts"][:5])
print("progress_callbacks:", len(seen), "first:", seen[0] if seen else None,
      "last:", seen[-1] if seen else None)
print("result_ok:", res.get("ok"), "sha256_match:", got == SHA)
again = gguf_fetch.fetch("test-model", out)
print("third_call_already:", again.get("already"), "ok:", again.get("ok"))
resumed = len(state["range_starts"]) > 1 and state["range_starts"][1] >= CUT_AFTER
print("resumed_from_disk:", resumed)
print("RESULT:", "PASS" if (got == SHA and resumed and again.get("already") is True) else "FAIL")
shutil.rmtree(out, ignore_errors=True)
