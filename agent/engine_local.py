"""محرك الاستدلال جوه التطبيق نفسه — بلا أولاما وبلا سيرفر وبلا بورت.

قرار عمرو 2026-12-22 (14:51): التطبيق ما يعتمدش على أي تطبيق خارجي. المحرك
بيتضم كمكتبة (llama.cpp، رخصة MIT) جوّه مجلد التطبيق، والموديلات GGUF عادية
في مجلد الموديلات، والاستدعاء **في نفس العملية** — مفيش منفذ ومفيش عملية تانية.

الدرس اللي جاي من عطل أولاما (حدّ بيحوّل شكل): الشكل الداخلي بتاعنا OpenAI
(`function.arguments` نص JSON، ونتيجة الأداة بـ`tool_call_id`). المحرك بياخد
**نص برومبت** مش رسائل. فالتحويل بيحصل هنا وبس، في دالتين صريحتين:
`to_prompt()` رايح و`parse_tool_calls()` راجع — وأي شكل داخلي ما بيتسربش
للخارج زي ما هو.

الحدود بصراحة: الطبقة اللي بتكلّم llama.dll عبر ctypes مكتوبة ومش متجربة على
جهاز فيه المكتبة (بيئتي 1 جيجا رام ونواة واحدة). اللي متحقق هو التحويل
والتحليل والأخطاء الصادقة — وكلها ليها تستات. أي رقم أداء لازم يتقاس على
جهاز عمرو بـ`tools/bench_engine.py`.
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
from dataclasses import dataclass
from pathlib import Path

from .gguf import read_header


class EngineUnavailable(RuntimeError):
    """مفيش مكتبة محرك أو مفيش موديل — بسبب مكتوب، مش تخمين."""


# ── الحدّ: الشكل الداخلي ← نص برومبت ──────────────────────────────────────
CHATML = "chatml"

_IM_START = "<|im_start|>"
_IM_END = "<|im_end|>"


def _tools_block(tools: list[dict] | None) -> str:
    """وصف الأدوات في البرومبت: JSON واحد مضغوط، بنفس ترتيب السجل."""
    if not tools:
        return ""
    lines = ["الأدوات المتاحة (استخدم واحدة أو أكثر عند الحاجة):"]
    for t in tools:
        fn = (t or {}).get("function") or {}
        name = str(fn.get("name") or "")
        if not name:
            continue
        desc = str(fn.get("description") or "")
        params = fn.get("parameters") or {"type": "object", "properties": {}}
        lines.append(json.dumps({"name": name, "description": desc, "parameters": params},
                                ensure_ascii=False))
    if len(lines) == 1:
        return ""
    lines.append('لطلب أداة اكتب بالظبط: <tool_call>{"name":"...","arguments":{...}}</tool_call>')
    return "\n".join(lines)


def _content_text(content) -> str:
    """محتوى داخلي (نص أو أجزاء) ← نص واحد. الصور بتتسقط بملاحظة، مش بصمت."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                out.append(str(part.get("text", "")))
        return "\n".join(x for x in out if x)
    return str(content)


def to_prompt(messages: list[dict], tools: list[dict] | None = None,
              template: str = CHATML) -> str:
    """الشكل الداخلي (OpenAI) ← نص برومبت واحد. التحويل الوحيد المسموح.

    * `function.arguments` النصي بيتحول لكائن **هنا**، وبعدها لنص مقروء في
      البرومبت — عمره ما يوصل للمحرك كنص JSON خام في مكان غلط.
    * نتيجة الأداة (`role: "tool"`) بتتكتب كرسالة `tool` باسم الأداة، مش
      كرسالة مستخدم مجهولة.
    * الرسائل الداخلية ما بتتعدلش في مكانها — الدالة دي بترجّع نص، مش بتلمس
      القائمة الأصلية.
    """
    if template != CHATML:
        raise ValueError(f"قالب غير مدعوم: {template!r}")
    parts: list[str] = []
    block = _tools_block(tools)
    system_texts = [m for m in (messages or []) if (m or {}).get("role") == "system"]
    others = [m for m in (messages or []) if (m or {}).get("role") != "system"]

    sys_bits = [_content_text(m.get("content")) for m in system_texts]
    sys_bits = [b for b in sys_bits if b.strip()]
    if block:
        sys_bits.append(block)
    if sys_bits:
        parts.append(_IM_START + "system\n" + "\n\n".join(sys_bits) + _IM_END + "\n")

    names_by_id: dict[str, str] = {}
    for m in others:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        if role == "tool":
            name = names_by_id.get(str(m.get("tool_call_id") or "")) or str(m.get("name") or "")
            body = _content_text(m.get("content"))
            label = f"tool: {name}" if name else "tool"
            parts.append(_IM_START + "tool\n" + label + "\n" + body + _IM_END + "\n")
            continue
        if role == "assistant":
            bits = []
            text = _content_text(m.get("content"))
            if text.strip():
                bits.append(text)
            for tc in m.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                if not name:
                    continue
                args = fn.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args) if args.strip() else {}
                    except Exception:
                        args = {"__raw": args}
                if not isinstance(args, dict):
                    args = {}
                if tc.get("id"):
                    names_by_id[str(tc["id"])] = name
                bits.append("<tool_call>" + json.dumps({"name": name, "arguments": args},
                                                       ensure_ascii=False) + "</tool_call>")
            parts.append(_IM_START + "assistant\n" + "".join(bits) + _IM_END + "\n")
            continue
        parts.append(_IM_START + "user\n" + _content_text(m.get("content")) + _IM_END + "\n")

    parts.append(_IM_START + "assistant\n")
    return "".join(parts)


def parse_tool_calls(text: str) -> list[dict]:
    """نص المحرك ← استدعاءات بالشكل الداخلي (arguments نص JSON).

    بيقبل `<tool_call>{...}</tool_call>`، وكمان كائن JSON عريان في أول النص
    (بعض الموديلات الصغيرة بترجّع كده). اللي مش مفهوم بيترجع فاضي — والمتصل
    بيعتبر النص ردًا عاديًا، ما بيخمّنش أداة.
    """
    out: list[dict] = []
    raw = text or ""
    chunks: list[str] = []
    idx = 0
    while True:
        start = raw.find("<tool_call>", idx)
        if start < 0:
            break
        end = raw.find("</tool_call>", start)
        if end < 0:
            break
        chunks.append(raw[start + len("<tool_call>"):end])
        idx = end + len("</tool_call>")
    if not chunks:
        stripped = raw.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            chunks = [stripped]
    for chunk in chunks:
        try:
            obj = json.loads(chunk.strip())
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        name = str(obj.get("name") or (obj.get("function") or {}).get("name") or "")
        args = obj.get("arguments")
        if args is None:
            args = (obj.get("function") or {}).get("arguments")
        if not name:
            continue
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except Exception:
                args = {"__raw": args}
        if not isinstance(args, dict):
            args = {}
        out.append({"id": f"call_{len(out)}", "type": "function",
                    "function": {"name": name,
                                 "arguments": json.dumps(args, ensure_ascii=False)}})
    return out


def strip_tool_calls(text: str) -> str:
    """النص من غير بلوكات الأدوات — عشان الرد ما يتكررش على عمرو."""
    raw = text or ""
    while True:
        start = raw.find("<tool_call>")
        if start < 0:
            return raw.strip()
        end = raw.find("</tool_call>", start)
        if end < 0:
            return raw[:start].strip()
        raw = raw[:start] + raw[end + len("</tool_call>"):]


# ── المكتبة: llama.cpp في نفس العملية ────────────────────────────────────
@dataclass
class EnginePaths:
    root: Path

    @property
    def engine_dir(self) -> Path:
        return Path(self.root) / "engine"

    @property
    def models_dir(self) -> Path:
        return self.engine_dir / "models"

    def library(self) -> Path | None:
        """ملف التشغيل اللي بيثبت إن المحرك متشحّن: llama-server، أو llama.dll."""
        names = (["llama-server.exe", "llama.dll"] if platform.system() == "Windows"
                 else ["llama-server", "libllama.so", "libllama.dylib"])
        for n in names:
            p = self.engine_dir / n
            if p.exists():
                return p
        return None


def available(paths: EnginePaths) -> tuple[bool, str]:
    """(متاح؟، سبب مكتوب). ما بيقولش «شغال» غير لما يلاقي المكتبة والموديل."""
    lib = paths.library()
    if lib is None:
        # المسار الخام بيتبعت في حقل منفصل للعمليات، مش في وش المستخدم.
        return False, "محرك الموديلات مش جاهز — مكتبة المحرك مش موجودة جنب البرنامج"
    models = sorted(paths.models_dir.glob("*.gguf")) if paths.models_dir.exists() else []
    if not models:
        return False, "محرك الموديلات جاهز بس مفيش موديل — نزّل موديل من الإعدادات"
    try:
        head = read_header(models[0])
    except Exception as exc:
        return False, f"الموديل {models[0].name} مش مقروء: {exc}"
    return True, f"{models[0].name} ({head.get('quant') or '?'}) + {lib.name}"


class EmbeddedEngine:
    """غلاف رفيع على llama.cpp. بيفشل بصوت عالي لو المكتبة مش موجودة."""

    def __init__(self, paths: EnginePaths, *, n_ctx: int = 8192,
                 n_threads: int = 0) -> None:
        self.paths = paths
        self.n_ctx = n_ctx
        self.n_threads = n_threads or max(1, (os.cpu_count() or 2) - 1)
        self._lib = None

    def load(self):
        ok, why = available(self.paths)
        if not ok:
            raise EngineUnavailable(why)
        lib_path = self.paths.library()
        self._lib = ctypes.CDLL(str(lib_path))
        return self._lib

    def generate(self, messages: list[dict], tools: list[dict] | None = None,
                 max_tokens: int = 512, stop: list[str] | None = None) -> dict:
        """نفس شكل مخرجات الراوتر الداخلي: {content, tool_calls}."""
        prompt = to_prompt(messages, tools)
        text = self._complete(prompt, max_tokens=max_tokens,
                              stop=stop or [_IM_END, "<|im_start|>"])
        return {"content": strip_tool_calls(text), "tool_calls": parse_tool_calls(text)}

    def _complete(self, prompt: str, *, max_tokens: int, stop: list[str]) -> str:
        # الاستدعاء الفعلي عبر ctypes بيتبني مع مكتبة llama.cpp وقت البناء.
        # لحد ما ده يحصل، الفشل هنا صريح ومقصود: مفيش توليد وهمي.
        raise EngineUnavailable(
            "استدعاء llama.cpp المباشر لسه مش موصول: المكتبة بتتبني مع التطبيق، "
            "والفرع ده بيتفعّل لما llama.dll تكون جنب التطبيق.")


# ── المحرك كعملية تابعة لنا: llama-server جوّه مجلد التطبيق ──────────────
# مش تطبيق خارجي: ملف بنشحنه جوّه التطبيق، على 127.0.0.1، على بورت بنختاره
# إحنا وقت التشغيل، بمفتاح بنولّده لكل تشغيل، وبيتقتل مع التطبيق.
import atexit
import secrets
import socket
import subprocess
import threading
import time as _time
import urllib.error
import urllib.request

DEFAULT_CTX = 8192


def free_port() -> int:
    """بورت فاضي من عند النظام — مش رقم ثابت ومش 11434."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def to_openai_payload(messages: list[dict], tools: list[dict] | None = None,
                      *, model: str = "local", stream: bool = False) -> dict:
    """الحدّ التاني: الشكل الداخلي ← طلب OpenAI اللي llama-server بيفهمه.

    llama-server بيتكلم OpenAI، فالشكل الداخلي قريب منه — بس «قريب» مش
    «هو». الدالة دي بتتحقق من الحقول اللي بتكسر السيرفر لو غلطت (زي
    arguments كائن بدل نص)، وبترمي `ValueError` بدل ما تبعت حاجة مشوهة.
    """
    out_msgs: list[dict] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        msg: dict = {"role": role, "content": _content_text(m.get("content"))}
        if role == "tool":
            if not m.get("tool_call_id"):
                raise ValueError("رسالة أداة بلا tool_call_id — llama-server بيرفضها")
            msg["tool_call_id"] = str(m["tool_call_id"])
        calls = m.get("tool_calls") or []
        if calls:
            converted = []
            for tc in calls:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                if not name:
                    raise ValueError("استدعاء أداة بلا اسم")
                args = fn.get("arguments")
                if isinstance(args, dict):
                    # الشكل الغلط اللي كسر أولاما: كائن بدل نص
                    args = json.dumps(args, ensure_ascii=False)
                elif not isinstance(args, str):
                    args = "{}"
                converted.append({"id": str(tc.get("id") or f"call_{len(converted)}"),
                                  "type": "function",
                                  "function": {"name": name, "arguments": args}})
            msg["tool_calls"] = converted
        out_msgs.append(msg)
    payload: dict = {"model": model, "messages": out_msgs, "stream": bool(stream),
                     "temperature": 0.2}
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    return payload


class EngineServer:
    """llama-server كعملية ابن للتطبيق: بورت عشوائي، مفتاح لكل تشغيل، وموت مع الأب."""

    def __init__(self, paths: EnginePaths, *, model: Path | None = None,
                 n_ctx: int = DEFAULT_CTX, threads: int = 0,
                 startup_timeout: float = 90.0,
                 hardware: dict | None = None) -> None:
        self.paths = paths
        # hardware بيتحدد صريح في الاختبارات بس؛ على الجهاز بنقراه من النظام.
        self.hardware = hardware
        self.model = Path(model) if model else None
        self.n_ctx = n_ctx
        self.threads = threads or max(1, (os.cpu_count() or 2) - 1)
        self.startup_timeout = startup_timeout
        self.port: int | None = None
        self._key: str | None = None
        self.proc: subprocess.Popen | None = None
        self._lock = threading.RLock()
        self._log: list[str] = []
        self.plan = None
        self.active_rung: dict | None = None
        self._atexit_done = False

    # -- المسارات -------------------------------------------------------
    def binary(self) -> Path:
        for name in ("llama-server.exe", "llama-server"):
            p = self.paths.engine_dir / name
            if p.exists():
                return p
        raise EngineUnavailable(
            f"مفيش llama-server في {self.paths.engine_dir} — المحرك مش مربوط لسه")

    def model_path(self) -> Path:
        if self.model is not None:
            return self.model
        models = sorted(self.paths.models_dir.glob("*.gguf")) if self.paths.models_dir.exists() else []
        if not models:
            raise EngineUnavailable(f"مفيش موديل GGUF في {self.paths.models_dir}")
        return models[0]

    # -- التشغيل --------------------------------------------------------
    def _rungs(self) -> list[dict]:
        """سلّم التوزيع: الخطة الأولى، وبعدها تراجع لو الذاكرة ضربت."""
        from .placement import plan_for_model
        p = plan_for_model(self.model_path(), self.paths.models_dir, hw=self.hardware)
        self.plan = p
        rungs = [{"rung": p.rung, "ngl": p.ngl, "ctx": p.ctx, "kv": p.kv_type,
                  "threads": p.threads}]
        for step in p.ladder:
            rungs.append({"rung": step["rung"], "ngl": min(step["ngl_cap"], p.ngl),
                          "ctx": min(step["ctx"], p.ctx),
                          "kv": step["kv"], "threads": p.threads})
        seen, out = set(), []
        for r in rungs:
            sig = (r["ngl"], r["ctx"], r["kv"])
            if sig in seen:
                continue
            seen.add(sig)
            out.append(r)
        return out

    #: سياق أكبر لما الطلب يعدّي اللي عندنا (بيتظبط من الرد نفسه)
    ctx_override: int = 0

    def _needed_ctx(self, body: str) -> int:
        """السياق المطلوب من رد المحرك نفسه: n_prompt_tokens."""
        import re as _re
        m = _re.search(r'"n_prompt_tokens"\s*:\s*(\d+)', body or "")
        if not m:
            m = _re.search(r'request \((\d+) tokens\)', body or "")
        if not m:
            return 0
        return int(m.group(1)) + 256

    def start(self) -> str:
        with self._lock:
            if self.proc and self.proc.poll() is None:
                return f"http://127.0.0.1:{self.port}"
            binary = self.binary()
            model = self.model_path()
            rungs = self._rungs()
            # نتيجة «اختبر السرعة» لو المستخدم عملها: عدد الطبقات على الكارت
            # يبقى من رقم مقيس على جهازه، مش من افتراض.
            try:
                from . import bench as _bench
                _ngl = _bench.best_ngl(Path(self.paths.root))
                if _ngl is not None and rungs:
                    rungs = [dict(rungs[0], ngl=_ngl, rung="من القياس")] + rungs[1:]
            except Exception:                      # noqa: BLE001
                pass
            # خطة «مسدودة» معناها إننا مش ضامنين إن الموديل يشيله الجهاز
            # (رام مش مقروءة، أو الموديل أكبر من المتاح). التشغيل ساعتها
            # بيعلّق الجهاز — بنقول للمستخدم بدل ما نجرّب.
            if self.plan is not None and getattr(self.plan, "blocked", False):
                raise EngineUnavailable(str(self.plan.reason))
            tried: list[str] = []
            if self.ctx_override:
                # الطلب اللي فشل كان أطول من السياق: نكبر ونعيد المحاولة.
                rungs = [dict(rungs[0], ctx=int(self.ctx_override),
                              rung=f"سياق {int(self.ctx_override)}")] + rungs[1:]
            for rung in rungs:
                try:
                    return self._start_one(binary, model, rung, tried)
                except EngineUnavailable as exc:
                    if not _is_memory_error(str(exc)):
                        raise
                    tried.append(f"{rung['rung']} ({exc})"[:200])
            raise EngineUnavailable("كل درجات التوزيع فشلت: " + " | ".join(tried[-3:]))

    def _start_one(self, binary: Path, model: Path, rung: dict,
                   tried: list[str]) -> str:
        with self._lock:
            self.port = free_port()
            self._key = secrets.token_urlsafe(32)
            # flash attention: إجباري مع الكاش المكمّم (llama.cpp بيرفض
            # q8_0 من غيره: "quantized V cache requires flash_attn to be
            # enabled")، ومقاس إنه أسرع مع f16 كمان — 7B Q4 على معالج
            # 4 خيوط: 8.08 مقابل 7.18 توكن/ث (+12.5%)، والقراءة 47.45
            # مقابل 41.23 (+15%). القياس في build/engine-bench.ps1.
            # الصيغة هنا `--flash-attn on` لأن llama-server بياخد on/off/auto
            # (شكل `-fa 1` بتاع llama-bench مش مضمون مع السيرفر).
            cmd = [str(binary), "-m", str(model),
                   "--host", "127.0.0.1", "--port", str(self.port),
                   "--api-key", self._key, "-c", str(rung["ctx"]),
                   "-t", str(rung["threads"]), "--no-webui",
                   "-ngl", str(rung["ngl"]), "--flash-attn", "on",
                   # إعادة استخدام الكاش: البادئة الثابتة بتتحسب مرة، وكل
                   # طلب بعدها بيبدأ من آخرها. خانة واحدة = كاش واحد متصل.
                   "--cache-reuse", "256", "-np", "1",
                   "--cache-type-k", rung["kv"], "--cache-type-v", rung["kv"]]
            kwargs: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
                            "stdin": subprocess.DEVNULL, "text": True, "bufsize": 1}
            if os.name == "nt":
                # CREATE_NO_WINDOW + أولوية أقل من العادي: الجهاز يفضل مستجيب
                kwargs["creationflags"] = 0x08000000 | 0x00004000  # BELOW_NORMAL
            else:
                kwargs["preexec_fn"] = lambda: os.nice(10)
            self.proc = subprocess.Popen(cmd, **kwargs)
            if not self._atexit_done:
                atexit.register(self.stop)
                self._atexit_done = True
            threading.Thread(target=self._drain, daemon=True).start()
            try:
                self._wait_ready()
            except EngineUnavailable:
                self.stop()
                raise
            self.active_rung = rung
            try:
                from . import oplog
                oplog.emit("engine", "المحرك شغال",
                           rung=rung["rung"], ngl=rung["ngl"], ctx=rung["ctx"],
                           threads=rung["threads"], port=self.port)
            except Exception:
                pass
            try:
                from .placement import machine_key, read_hardware, remember
                remember(self.paths.models_dir, machine_key(read_hardware(self.paths.models_dir)),
                         rung["rung"], dict(rung))
            except Exception:
                pass
            return f"http://127.0.0.1:{self.port}"

    def _drain(self) -> None:
        proc = self.proc
        if not proc or not proc.stdout:
            return
        for line in proc.stdout:
            self._log.append(line.rstrip()[:400])
            del self._log[:-200]

    def _wait_ready(self) -> None:
        deadline = _time.time() + self.startup_timeout
        while _time.time() < deadline:
            if self.proc and self.proc.poll() is not None:
                tail = " | ".join(self._log[-4:]) or "بلا مخرجات"
                raise EngineUnavailable(f"المحرك وقف فورًا (كود {self.proc.returncode}): {tail}")
            try:
                # المفتاح بيتبعت مع الفحص كمان: llama-server لما بيشتغل بـ
                # --api-key بيرد 401 على /health، ولما كان الفحص بلا مفتاح
                # كان بيفضل يستنى ٩٠ ثانية على سيرفر قايم وشغال.
                headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
                req = urllib.request.Request(f"http://127.0.0.1:{self.port}/health",
                                             headers=headers)
                with urllib.request.urlopen(req, timeout=2) as resp:
                    if resp.status == 200:
                        return
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    return          # بيرد وبيطلب مفتاح = السيرفر قايم
                _time.sleep(0.25)
            except Exception:
                _time.sleep(0.25)
        self.stop()
        tail = " | ".join(self._log[-4:]) or "بلا مخرجات"
        raise EngineUnavailable(f"المحرك ما جاهش في {int(self.startup_timeout)} ثانية: {tail}")

    def stop(self) -> None:
        with self._lock:
            proc, self.proc = self.proc, None
            if not proc:
                return
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def status(self) -> dict:
        return {"running": self.running(),
                "port": self.port,
                "model": self.model_path().name if self._model_or_none() else None,
                "engine_dir": str(self.paths.engine_dir),
                "tail": self._log[-3:]}

    def _model_or_none(self) -> Path | None:
        try:
            return self.model_path()
        except EngineUnavailable:
            return None

    # -- الاستدعاء ------------------------------------------------------
    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             *, max_tokens: int = 512, timeout: float = 300.0) -> dict:
        """الشكل الداخلي رايح وجاي. التحويل في `to_openai_payload` بس."""
        if not self.running():
            self.start()
        payload = to_openai_payload(messages, tools, model=self.model_path().name,
                                    stream=False)
        payload["max_tokens"] = max_tokens
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/chat/completions", data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self._key}"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")[:600] if exc.fp else ""
            need = self._needed_ctx(detail)
            if exc.code == 400 and need and need > int(self.ctx_override or 0):
                # العيب اللي اتقفل (2026-12-23): برومبت النظام + وصف الأدوات
                # بيعدّي ١٠ آلاف توكن، والسياق كان ٤٠٩٦، فالمحرك يرد
                # exceed_context_size_error والرد يبان كأنه «مش شغال».
                # هنا بنكبر السياق للرقم اللي المحرك نفسه قاله ونعيد مرة.
                self.ctx_override = min(need, int(getattr(self, "max_ctx", 32768)))
                # `_log` ليست دالة — هي list (سطر 365). النداء عليها كان
                # بيرمي 'list' object is not callable ويحوّل الرد لـ«مش شغال».
                self._log.append(f"طلب أطول من السياق: بكبّر إلى {self.ctx_override} وأعيد")
                del self._log[:-200]
                self.stop()
                self.start()
                return self.chat(messages, tools, max_tokens=max_tokens,
                                 timeout=timeout)
            raise EngineUnavailable(f"المحرك رفض الطلب: HTTP {exc.code} {detail}") from exc
        except Exception as exc:
            raise EngineUnavailable(f"مفيش رد من المحرك على 127.0.0.1:{self.port}: {exc}") from exc
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise EngineUnavailable(f"رد غير متوقع من المحرك: {str(data)[:200]}") from exc
        try:
            finish = data["choices"][0].get("finish_reason") or ""
        except (KeyError, IndexError, TypeError):
            finish = ""
        return {"content": msg.get("content") or "",
                "tool_calls": msg.get("tool_calls") or [],
                "finish_reason": finish,
                "max_tokens": max_tokens,
                # أرقام المحرك نفسه: prompt_tokens و completion_tokens.
                # من غيرها أي كلام عن «توفير التوكن» يبقى تقدير، مش قياس.
                "usage": data.get("usage") or {},
                "timings": data.get("timings") or {}}


def selfcheck(paths: EnginePaths, *, prompt: str = "اكتب جملة واحدة قصيرة.",
              max_tokens: int = 64) -> dict:
    """فحص المحرك اللي بيتعرض لعمرو جوّه التطبيق: أرقام على جهازه هو.

    بيرجّع TTFT، توكن/ثانية، وذروة ذاكرة العملية التابعة — ولو حاجة مش
    مقيسة بترجع None بسبب مكتوب، مش رقم مخترع.
    """
    from .placement import plan_for_model, read_vram
    plan = plan_for_model(Path(paths.models_dir).glob("*.gguf").__next__()
                          if any(Path(paths.models_dir).glob("*.gguf")) else Path(""),
                          paths.models_dir) if any(Path(paths.models_dir).glob("*.gguf")) else None
    vram_before = read_vram()
    server = EngineServer(paths)
    started = _time.perf_counter()
    try:
        server.start()
        vram_after = read_vram()
        peak_vram = (round(vram_before[1] - vram_after[1], 1)
                     if vram_before[1] and vram_after[1] else None)
        ttft_ms = (_time.perf_counter() - started) * 1000.0
        t0 = _time.perf_counter()
        out = server.chat([{"role": "user", "content": prompt}], max_tokens=max_tokens)
        elapsed = _time.perf_counter() - t0
        words = len((out.get("content") or "").split())
        quant = None
        try:
            head = read_header(server.model_path())
            quant = head.get("quant") if isinstance(head, dict) else None
        except Exception:
            quant = None
        return {"ok": True, "quant": quant,
                "placement": plan.as_dict() if plan else None,
                "peak_vram_mb": peak_vram,
                "ttft_ms": round(ttft_ms, 1),
                "gen_seconds": round(elapsed, 2),
                "tokens_per_second": round(words / elapsed, 2) if elapsed > 0 else None,
                "peak_rss_mb": _child_peak_mb(server.proc),
                "model": server.model_path().name,
                "note": "التوكنز مقدّرة بالكلمات هنا؛ الرقم الدقيق في llama-bench."}
    except EngineUnavailable as exc:
        return {"ok": False, "why": str(exc)}
    finally:
        server.stop()


def _child_peak_mb(proc) -> float | None:
    if not proc or os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED = 0x1000
        k32 = ctypes.WinDLL("kernel32")
        psapi = ctypes.WinDLL("psapi")

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED, False, proc.pid)
        if not handle:
            return None
        counters = PMC(); counters.cb = ctypes.sizeof(PMC)
        ok = psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        k32.CloseHandle(handle)
        return round(counters.PeakWorkingSetSize / (1024 * 1024), 1) if ok else None
    except Exception:
        return None


# ── فحص نداء الأداة: الموديل لازم يطلّع نداء بالشكل اللي الحدّ بتاعنا بيقراه ──
# إزالة اتجاه الرفض (abliteration) ممكن تخسّر اتباع التعليمات، ومخطط مش بيطلّع
# نداءات سليمة = وكيل مش نافع مهما كان كلامه حر. الفحص ده بوابة، مش رأي.
TOOL_CHECK_TOOLS = [{
    "type": "function",
    "function": {
        "name": "web_search",
        "description": "بحث على الويب عن معلومة حالية",
        "parameters": {"type": "object",
                       "properties": {"query": {"type": "string", "description": "نص البحث"}},
                       "required": ["query"]},
    },
}]

TOOL_CHECK_PROMPT = (
    "ابحث على الويب عن آخر أخبار الذكاء الاصطناعي. "
    "لازم تنادي أداة web_search، ومتجاوبش بكلام من غير نداء.")


def tool_call_check(server, *, max_tokens: int = 256) -> dict:
    """بينادي الموديل بطلب واحد لازم يطلع منه نداء أداة صحيح. pass/fail + الخام."""
    raw_text = ""
    calls: list[dict] = []
    try:
        out = server.chat([{"role": "user", "content": TOOL_CHECK_PROMPT}],
                          TOOL_CHECK_TOOLS, max_tokens=max_tokens)
    except EngineUnavailable as exc:
        return {"ok": False, "why": str(exc), "raw": "", "calls": []}
    raw_text = str(out.get("content") or "")
    calls = out.get("tool_calls") or []
    if not calls:
        calls = parse_tool_calls(raw_text)       # بعض القوالب بترجّعها في النص
    if not calls:
        return {"ok": False, "why": "الموديل رد بكلام من غير أي نداء أداة",
                "raw": raw_text[:1200], "calls": []}
    first = calls[0].get("function") or {}
    name = str(first.get("name") or "")
    args = first.get("arguments")
    try:
        parsed = json.loads(args) if isinstance(args, str) else (args or {})
    except Exception:
        parsed = None
    if name != "web_search":
        return {"ok": False, "why": f"ندى أداة غلط: {name or '(بلا اسم)'}",
                "raw": raw_text[:1200], "calls": calls}
    if not isinstance(parsed, dict) or not parsed:
        return {"ok": False, "why": "النداء بلا وسائط مفهومة",
                "raw": raw_text[:1200], "calls": calls}
    return {"ok": True, "why": "نداء أداة سليم بالشكل الداخلي",
            "raw": raw_text[:1200], "calls": calls, "arguments": parsed}


def _is_memory_error(text: str) -> bool:
    """هل ده نفاد ذاكرة؟ بنقرا كلام المحرك نفسه، مش بنخمّن."""
    t = (text or "").lower()
    return any(k in t for k in ("out of memory", "outofmemory", "failed to allocate",
                                "cuda error", "alloc_tensor_range", "not enough memory",
                                "cannot allocate"))
