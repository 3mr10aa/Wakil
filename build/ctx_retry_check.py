"""إثبات محلي: خطأ السياق من المحرك بيكبّر السياق ويعيد، من غير TypeError."""
import io, json, sys, urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# كونسول ويندوز بيستخدم charmap، وطباعة نص عربي بترمي UnicodeEncodeError
# (فشلت الخطوة في CI بسببها). الترميز لازم UTF-8 قبل أي طباعة.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:                                # noqa: BLE001
        pass
import tempfile
from agent.engine_local import EngineServer, EnginePaths

tmp = Path(tempfile.mkdtemp())
eng = EngineServer(EnginePaths(tmp))
eng.port = 6553
eng._key = "k"
eng.ctx_override = 0
calls = {"n": 0}

def fake_urlopen(req, timeout=0):
    calls["n"] += 1
    if calls["n"] == 1:
        body = json.dumps({"error": {"type": "exceed_context_size_error",
                                     "n_prompt_tokens": 5000, "n_ctx": 4096}}).encode()
        raise urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(body))
    class R(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False
    return R(json.dumps({"choices": [{"message": {"content": "أهلاً"}}]}).encode())

models = tmp / "engine" / "models"
models.mkdir(parents=True, exist_ok=True)
(models / "fake.Q4_K_M.gguf").write_bytes(b"GGUF" + b"\0" * 64)
eng.running = lambda: True
eng.start = lambda *a, **k: True
eng.stop = lambda *a, **k: True
import agent.engine_local as el
el.urllib.request.urlopen = fake_urlopen

out = eng.chat([{"role": "user", "content": "مرحبا"}])
print("reply:", out["content"])
print("ctx_override:", eng.ctx_override)
print("calls:", calls["n"])
assert out["content"] == "أهلاً", out
assert eng.ctx_override >= 5000, eng.ctx_override
assert calls["n"] == 2, calls["n"]
print("PASS: ctx retry works, no 'list object is not callable'")
