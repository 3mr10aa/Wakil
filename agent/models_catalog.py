"""Local model download options (v1.0.6) — catalog, pull, primary switch.

Hardware guidance targets Amr's laptop: i7 gen8 / Quadro P2000 4GB /
8GB RAM / 256GB SSD. Two-model strategy: a balanced daily model plus an
open/heavy model for hard tasks; the router falls back across providers.
Only catalog names may be pulled or set primary — no arbitrary strings
ever reach a subprocess.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

OLLAMA_BASE = "http://localhost:11434"
EMBED_MODEL = "nomic-embed-text"
OPEN_MODEL = "richardyoung/qwen2.5-7b-instruct-abliterated"
BALANCED_MODEL = "qwen3:4b"
LIGHT_MODEL = "qwen2.5:3b"
# The model the app fetches by default. It is a default, not Amr's choice:
# he asked for the strongest no-refusal build his machine can run, and that one
# is not confirmed yet (it has to run here first).
#: الموديل الافتراضي بعد قرار أمرو (٢٢ ديسمبر ٢٠٢٦) — متحقَّق على T4:
#: بيرد، بينادي أداة بـJSON صحيح، مفيش رفض، 37.26 توكن/ث، 4,657 ميجا VRAM.
DEFAULT_MODEL = "huihui_ai/qwen2.5-abliterate:7b"
DEFAULT_FETCH_MODEL = DEFAULT_MODEL

#: بصمة وحجم الطبقة اللي بعد التنزيل بنتحقق منها قبل ما نقول «موجود».
VERIFIED_MODELS = {
    DEFAULT_MODEL: {"bytes": 4_683_074_048,
                    "digest_prefix": "103482475c9b",
                    "digest_suffix": "2219",
                    "quant": "Q4_K_M"},
}
BIG_MODEL = DEFAULT_FETCH_MODEL

CATALOG = (
    {"name": "qwen2.5:7b", "role": "large", "size_gb": 4.7,
     "label_ar": "Qwen2.5 7B — النسخة العادية",
     "ram_ar": "حوالي 5 جيجا رام وهو شغال",
     "note_ar": "عربيته قوية، لكنه بيرفض في بعض الطلبات — مش النسخة اللي طلبتها.",
     "primary": True},
    {"name": DEFAULT_MODEL, "role": "default",
     "size_gb": 4.36,
     "label_ar": "Qwen2.5 7B Abliterated (huihui_ai) — الافتراضي",
     "ram_ar": "حوالي 5 جيجا رام وهو شغال (اتقاس 4,657 ميجا VRAM)",
     "note_ar": "بلا رفض، واتحقّق على كارت T4: رد «Cairo.» ونادى أداة بـJSON "
                "صحيح، 37.26 توكن/ث، الحجم 4,683,074,048 بايت Q4_K_M، "
                "والبصمة 103482475c9b…2219.",
     "primary": True},
    {"name": "huihui_ai/qwen3-abliterated:8b", "role": "tested_rejected",
     "size_gb": 4.68,
     "label_ar": "Qwen3 8B Abliterated — متجرّب ومرفوض",
     "ram_ar": "احتياجه 9.9 جيجا VRAM — أكبر من جهازك",
     "note_ar": "بينادي الأداة، بس بيرد فاضي لأنه بيفكر قبل الرد، وبياخد "
                "9,911 ميجا VRAM. مرفوض كافتراضي — بيتعرض للمعلومة بس.",
     "primary": False},
    {"name": BALANCED_MODEL, "role": "balanced", "size_gb": 2.5,
     "label_ar": "Qwen3 4B — المتوازن (الافتراضي المقترح)",
     "ram_ar": "مريح على 8 جيجا رام مع برامج تانية مفتوحة",
     "note_ar": "أفضل توازن ذكاء/سرعة لجهازك: عربي وكود واستدلال، "
                "وسياق 8192 بدايةً آمنة.",
     "primary": True},
    {"name": OPEN_MODEL, "role": "open_heavy", "size_gb": 4.7,
     "label_ar": "Qwen2.5 7B Abliterated — بلا رفض (أوزان معدّلة)",
     "ram_ar": "حوالي 5 جيجا رام وهو شغال، وبيضغط 8 جيجا؛ اقفل البرامج التقيلة",
     "note_ar": "ده نوع اللي طلبته: نسخة معدّلة الأوزان بترفض أقل. "
                "لسه ما اشتغلتش هنا، فمش هقول إنها الأقوى قبل ما تجرب.",
     "primary": True},
    {"name": LIGHT_MODEL, "role": "light", "size_gb": 1.9,
     "label_ar": "Qwen2.5 3B — الخفيف السريع",
     "ram_ar": "خفيف جداً على 8 جيجا رام",
     "note_ar": "عربي قوي وسرعة عالية للمهام اليومية البسيطة.",
     "primary": True},
    {"name": EMBED_MODEL, "role": "embed", "size_gb": 0.274,
     "label_ar": "nomic-embed-text — موديل الذاكرة",
     "ram_ar": "صغير، شغال جنب أي موديل أساسي",
     "note_ar": "الذاكرة الدلالية: يفتكر بالمعنى مش بالكلمة حرفياً.",
     "primary": False},
)
_BY_NAME = {m["name"]: m for m in CATALOG}
PRIMARY_CHOICES = tuple(m["name"] for m in CATALOG if m["primary"])


def catalog_entry(name: str) -> dict | None:
    return _BY_NAME.get((name or "").strip())


def engine_binary(root=None) -> str:
    """The engine inside the app folder first, a system Ollama only as a fallback."""
    from pathlib import Path
    from .engine import find_binary
    from .config import Config
    base = Path(root) if root is not None else Config.package_root()
    found = find_binary(base)
    return str(found) if found else "ollama"


def pull_command(name: str, root=None) -> list[str]:
    if catalog_entry(name) is None:
        raise ValueError(f"موديل غير معروف: {name}")
    return [engine_binary(root), "pull", name.strip()]


def pull_env(models_dir=None, host: str = "") -> dict:
    """The same environment the app's own engine runs with.

    Without this a pull lands in the user's default Ollama folder, the engine
    keeps reading ours, and the model stays invisible — which is exactly the
    bug that made a complete 2.1 GB store look missing.
    """
    import os as _os
    env = dict(_os.environ)
    if models_dir:
        env["OLLAMA_MODELS"] = str(models_dir)
    if host:
        env["OLLAMA_HOST"] = host
    return env


def installed_models(fetch=None, base_url: str = "") -> dict:
    if fetch is None:
        def fetch(url):
            with urllib.request.urlopen(url, timeout=3) as r:  # noqa: S310 local
                return json.loads(r.read().decode("utf-8"))
    try:
        data = fetch(f"{base_url or OLLAMA_BASE}/api/tags")
        names = sorted({str(m.get("name", "")) for m in data.get("models", [])})
        return {"ollama_up": True, "installed": names}
    except (urllib.error.URLError, OSError, ValueError):
        # Engine not running yet: the folder itself is still the truth about
        # what he already has on disk. Never report "nothing" while files
        # sit in the models folder.
        try:
            from .model_store import installed_from_disk
            found = installed_from_disk()
        except Exception:            # noqa: BLE001 - a disk read must not raise here
            found = []
        return {"ollama_up": False, "installed": found,
                "from_disk": True}


def _is_installed(name: str, installed: list[str]) -> bool:
    return any(n == name or n.startswith(name + ":") or
               name.startswith(n.split(":")[0] + "/") and n.split(":")[0] == name
               for n in installed)


def verify_manifest(models_dir, name: str) -> dict:
    """بعد التنزيل: هل اللي على القرص هو الموديل اللي اتفقنا عليه؟

    الحجم والبصمة من المانيفست نفسه، مش من رد المحرك. مفيش تخمين.
    """
    from .model_store import installed_detail
    want = VERIFIED_MODELS.get(name)
    detail = installed_detail(Path(models_dir))
    row = next((r for r in detail["models"] if r["name"] == name), None)
    if row is None:
        return {"ok": False, "reason": "not_found",
                "message": "التنزيل خلص بس مفيش مانيفست للموديل في المجلد."}
    if row.get("state") != "كامل":
        return {"ok": False, "reason": "incomplete",
                "message": "الموديل ناقص طبقة — مش هقول إنه متثبّت."}
    if not want:
        return {"ok": True, "reason": "unpinned",
                "message": "اتنزّل (مفيش بصمة مثبّتة للموديل ده)."}
    digest = str(row.get("model_digest", "")).lower()
    size = int(row.get("model_bytes") or 0)
    if size != want["bytes"]:
        return {"ok": False, "reason": "size_mismatch",
                "message": (f"حجم الموديل {size} بايت والمتوقع "
                            f"{want['bytes']} — مش هو.")}
    if not (digest.startswith(want["digest_prefix"]) and
            digest.endswith(want["digest_suffix"])):
        return {"ok": False, "reason": "digest_mismatch",
                "message": "بصمة الموديل مختلفة عن اللي اتأكدنا منه — مش هو."}
    return {"ok": True, "reason": "verified",
            "message": (f"اتنزّل واتحقق: {want['quant']}، "
                        f"{want['bytes']:,} بايت، بصمة {digest[:12]}…"
                        f"{digest[-4:]}.")}


def short_path(path: str, root: Path) -> str:
    """مسار قصير للشاشة: نسبةً لمجلد البرنامج لو جوّاه، وإلا آخر تلات أجزاء."""
    sep = "\\" if os.name == "nt" else "/"
    try:
        rel = Path(path).resolve().relative_to(Path(root).resolve())
        parts = rel.parts or (Path(path).name,)
    except (ValueError, OSError):
        parts = Path(path).parts[-3:]
    return sep.join(parts)


def _last_probe(cfg) -> dict | None:
    try:
        from .model_probe import last
        return last(cfg)
    except Exception:                                    # noqa: BLE001
        return None


def models_status(cfg, fetch=None, pull_state=None) -> dict:
    """What the engine we run says it has — not what the folder looks like."""
    from pathlib import Path
    from .engine import Engine
    from .engine_install import installer_state
    from .model_store import (installed_detail, inventory,
                              models_dir as _models_dir)

    root = Path(cfg.package_root())
    engine_obj = Engine(root,
                        models=(Path(cfg.models_dir) if getattr(cfg, "models_dir", "") else None),
                        binary_path=(Path(cfg.engine_path) if getattr(cfg, "engine_path", "") else None))
    engine = engine_obj.status()
    seen = engine.get("visible_models")
    info = installed_models(fetch, base_url=engine.get("base_url", "")) \
        if seen is None else {"ollama_up": True, "installed": list(seen)}
    primary = cfg.providers[0].model if getattr(cfg, "providers", None) else ""
    detail = installed_detail(_models_dir(cfg))
    detail["path_short"] = short_path(detail["path"], root)
    states = {row["name"]: row.get("state", "")
              for row in detail.get("models", [])}
    items = []
    for m in CATALOG:
        seen = _is_installed(m["name"], info["installed"])
        row_state = states.get(m["name"], "")
        items.append({**m,
                      # «موجود» يعني مانيفست كامل وطبقاته موجودة، مش اسم في قايمة
                      "installed": bool(row_state == "كامل" or
                                        (seen and not row_state)),
                      "state": row_state or ("كامل" if seen else ""),
                      "is_primary": m["name"] == primary,
                      "pull_command": " ".join(pull_command(m["name"]))})
    install = installer_state(root)
    here = inventory(_models_dir(cfg))
    # اللي متثبت فعلاً: من المجلد نفسه، مش من الكتالوج (اتحسب فوق).
    inside_app = str(_models_dir(cfg)).startswith(str(root))
    return {"ollama_up": info["ollama_up"], "engine": engine, "install": install,
            "engine_binary": engine.get("binary", ""),
            "engine_bundled": engine.get("bundled", False),
            "engine_owned": engine.get("owned", False),
            "engine_url": engine.get("base_url", ""),
            "engine_sees": info["installed"],
            "engine_sees_ok": seen is not None,
            "models_dir": engine.get("models_dir", "") or str(_models_dir(cfg)),
            "models_found": here["models"], "primary": primary,
            "inventory": here, "inside_app": inside_app,
            "needs_model": not info["installed"],
            "catalog": items, "pull": pull_state or
            {"running": False, "model": "", "done": False, "ok": None,
             "message": "", "percent": 0},
            "hardware_ar": "جهازك: i7 جيل ثامن + Quadro P2000 4GB + "
                           "رام 8GB",
            # آخر فحص موديل، لو حصل. غيابه مش خطأ ومش بيطلع سطر.
            "installed_detail": detail,
            "default_model": DEFAULT_MODEL,
            "verified": verify_manifest(_models_dir(cfg), DEFAULT_MODEL),
            "probe": _last_probe(cfg),
            "probe_enabled": bool(getattr(cfg, "model_probe_enabled", False))}


class ModelPuller:
    """One-click pull through the engine we run, never through a console.

    Two defects came out of doing this with a subprocess: a black console
    window opened on his desktop, and the download landed in the user's default
    Ollama folder instead of ours. Both go away by asking our own engine over
    HTTP to do the pull: the engine writes into the OLLAMA_MODELS it was started
    with, and nothing is spawned, so nothing can flash a window.
    """

    def __init__(self, base_url: str = "", opener=None, models_dir=None):
        self.base_url = (base_url or OLLAMA_BASE).rstrip("/")
        self._opener = opener
        self._models_dir = models_dir
        self._lock = threading.Lock()
        self.state = {"running": False, "model": "", "done": False,
                      "ok": None, "message": "", "percent": 0,
                      "completed": 0, "total": 0, "speed_bps": 0,
                      "eta_seconds": 0, "where": str(models_dir or "")}

    # ------------------------------------------------------------- helpers
    def _set(self, **fields) -> None:
        with self._lock:
            self.state.update(fields)

    @staticmethod
    def parse_line(line: str) -> dict:
        line = (line or "").strip()
        if not line.startswith("{"):
            return {}
        try:
            data = json.loads(line)
        except ValueError:
            return {}
        out: dict = {}
        for key in ("total", "completed"):
            if isinstance(data.get(key), int):
                out[key] = data[key]
        if data.get("status"):
            out["status"] = str(data["status"])
        if data.get("error"):
            out["error"] = str(data["error"])
        return out

    @staticmethod
    def _progress_message(percent: int, done: int, total: int, eta: int,
                          status: str) -> str:
        gb = 1024 ** 3
        if status == "verifying sha256 digest":
            return "بنراجع الملف بعد التنزيل…"
        if status in ("writing manifest", "success"):
            return "خلص التنزيل."
        if not total:
            return "بنبدأ التنزيل…"
        left = ""
        if eta:
            mins, secs = divmod(eta, 60)
            left = f" — فاضل {mins} دقيقة" if mins else f" — فاضل {secs} ثانية"
        return (f"بننزّل {done / gb:.2f} من {total / gb:.2f} جيجا "
                f"({percent}%){left}")

    # ------------------------------------------------------------- lifecycle
    def start(self, name: str) -> dict:
        if catalog_entry(name) is None:
            return {"ok": False, "message": "موديل غير معروف."}
        with self._lock:
            if self.state["running"]:
                return {"ok": False, "message": "فيه تنزيل شغال بالفعل."}
            self.state = {"running": True, "model": name, "done": False,
                          "ok": None, "message": f"بنبدأ تنزيل {name}…",
                          "percent": 0, "completed": 0, "total": 0,
                          "speed_bps": 0, "eta_seconds": 0,
                          "where": self._models_dir or ""}
        threading.Thread(target=self._run, args=(name,), daemon=True).start()
        return {"ok": True, "message": self.state["message"]}

    def _run(self, name):
        ok, message = False, "التنزيل وقف — بيكمّل من حيث ما وقف لما تجرّب تاني."
        try:
            ok, message = self._pull_over_http(name)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            message = f"مش قادر أوصل للمحرك عشان ينزّل: {type(exc).__name__}"
        if ok and self._models_dir:
            # التنزيل مش دليل: بنقيس الملف اللي نزل قبل ما نقول «موجود».
            check = verify_manifest(self._models_dir, name)
            if check["ok"]:
                message = check["message"]
            else:
                ok = False
                message = check["message"]
        self._set(running=False, done=True, ok=ok, message=message)

    def _pull_over_http(self, name: str) -> tuple[bool, str]:
        opener = self._opener or urllib.request.urlopen
        body = json.dumps({"name": name, "stream": True}).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/api/pull", data=body, method="POST",
            headers={"Content-Type": "application/json"})
        started = time.time()
        last_bytes, last_at, speed = 0, started, 0.0
        with opener(request, timeout=3600) as response:
            for raw in response:
                info = self.parse_line(raw.decode("utf-8", "replace"))
                if not info:
                    continue
                if info.get("error"):
                    return False, f"المحرك رفض التنزيل: {info['error']}"
                total = info.get("total", self.state.get("total", 0))
                done = info.get("completed", self.state.get("completed", 0))
                now = time.time()
                if now - last_at >= 0.5 and done > last_bytes:
                    speed = (done - last_bytes) / (now - last_at)
                    last_bytes, last_at = done, now
                percent = int(100 * done / total) if total else 0
                eta = int((total - done) / speed) if speed > 0 and total > done else 0
                self._set(completed=done, total=total, percent=percent,
                          speed_bps=int(speed), eta_seconds=eta,
                          message=self._progress_message(percent, done, total, eta,
                                                         info.get("status", "")))
                if info.get("status") in ("success", "writing manifest"):
                    return True, f"اتنزّل {name} ✓"
        return True, f"اتنزّل {name} ✓"

    # --------------------------------------------------------------- status
    def status(self) -> dict:
        with self._lock:
            return dict(self.state)


def patch_primary_model_text(text: str, name: str) -> str:
    if name not in PRIMARY_CHOICES:
        raise ValueError(f"موديل أساسي غير معروف: {name}")
    from .tomlwrite import toml_string
    text, n = re.subn(r'(?m)^(\s*model\s*=\s*).*$',
                      lambda m: m.group(1) + toml_string(name), text, count=1)
    if n == 0:
        text += (f'\n[[providers]]\nname = "ollama"\nkind = "ollama"\n'
                 f'base_url = "http://localhost:11434/v1"\n'
                 f'num_ctx = 8192\nmodel = {toml_string(name)}\n')
    return text


def apply_primary_model(cfg, name: str, installed: list[str] | None = None) -> dict:
    """Persist + apply live; keep other installed catalog models as
    fallback providers so the router can choose across them."""
    if name not in PRIMARY_CHOICES:
        raise ValueError(f"موديل أساسي غير معروف: {name}")
    path = Path(getattr(cfg, "config_path", "config.toml"))
    if path.is_file():
        path.write_text(patch_primary_model_text(
            path.read_text(encoding="utf-8"), name), encoding="utf-8")
    from .config import ProviderCfg
    if not cfg.providers:
        cfg.providers = [ProviderCfg(name="ollama", kind="ollama",
            base_url="http://localhost:11434/v1", model=name, num_ctx=8192)]
    cfg.providers[0].model = name
    cfg.providers[0].num_ctx = 8192 if name != LIGHT_MODEL else 16384
    known = {p.model for p in cfg.providers}
    for m in CATALOG:
        if (m["primary"] and m["name"] != name and m["name"] not in known
                and installed and _is_installed(m["name"], installed)):
            cfg.providers.append(ProviderCfg(
                name="ollama-" + m["role"], kind="ollama",
                base_url="http://localhost:11434/v1", model=m["name"],
                num_ctx=8192))
    return {"ok": True, "primary": name,
            "providers": [p.model for p in cfg.providers],
            "message": f"الموديل الأساسي بقى {name} — مطبّق دلوقتي "
                       "ومحفوظ لبعد إعادة التشغيل."}
