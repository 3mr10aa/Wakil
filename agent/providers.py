"""Provider router: Ollama local default, fallback chain, per-task routing.

All providers speak the OpenAI-compatible /chat/completions API, which
Ollama, LM Studio, OVH AI Endpoints and Kilo keyless all expose.
No key is required for local/anonymous providers; keys come from env only.
"""
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
import time
import threading
from collections import deque
from collections.abc import Iterator

from .config import Config, ProviderCfg
from .redact import redact


class ProviderError(RuntimeError):
    pass


class ProviderHTTPError(ProviderError):
    """The provider answered, but rejected the request (v1.0.7).

    Kept separate from connection failures so the agent can say «المحرك رد
    ورفض الطلب» instead of «مش قادر أوصل» — the two need different fixes.
    """

    def __init__(self, message: str, status: int = 0, body: str = "",
                 url: str = "", retry_after: float = 0.0):
        super().__init__(message)
        self.status = int(status or 0)
        self.body = body or ""
        self.url = url or ""
        # المزود بيقول استنى قد إيه — بنحترمه بدل ما نخمّن.
        self.retry_after = float(retry_after or 0.0)


def _post(url: str, payload: dict, key: str, timeout: float) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {key}"} if key else {})},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")[:300] if e.fp else ""
        raise ProviderHTTPError(redact(f"{url}: HTTP {e.code} {body}"),
                                e.code, body, url) from e
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise ProviderError(redact(f"{url}: {e}")) from e


def _get(url: str, key: str, timeout: float) -> dict:
    req = urllib.request.Request(
        url, headers={**({"Authorization": f"Bearer {key}"} if key else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise ProviderError(redact(f"{url}: {e}")) from e


class Router:
    def __init__(self, cfg: Config, transport=None, policy=None):
        """transport: optional callable(provider, messages, stream) for tests/mocks.

        ``policy``: دالة (task) -> مجموعة أسماء مزودين مسموحين، أو None.
        لو رجّعت مجموعة فاضية، النداء بيترفض. الفرض هنا مش في المستدعي،
        فأي مسار (خطة، مراجعة، مقارنة، مهمة مجدولة) بيعدّي عليه.
        """
        self.cfg = cfg
        self.policy = policy
        self.transport = transport
        self.last_used: str = ""
        self._lock = threading.RLock()
        self._stats_path = None
        self._stats_error = ""
        try:
            from pathlib import Path as _P
            self._stats_path = _P(cfg.data_dir) / "provider-stats.json"
        except Exception as exc:
            # إحصائيات المزوّدين اختيارية، بس غيابها مش صمت: السبب بيتسجّل
            # وبيبان في لقطة التوجيه.
            self._stats_error = f"{type(exc).__name__}: {exc}"
        self._stats: dict = {}
        if self._stats_path and self._stats_path.exists():
            try:
                self._stats = json.loads(self._stats_path.read_text(encoding="utf-8"))
            except Exception as exc:
                self._stats = {}
                self._stats_error = f"قراءة {self._stats_path}: {type(exc).__name__}: {exc}"
        self._no_tools: set[str] = set()
        self._health: dict[str, dict] = {
            p.name: {"failures": 0, "cooldown_until": 0.0,
                     "last_error": "", "last_success": None}
            for p in cfg.providers
        }
        # التبريد بنطاق (مزود، موديل، مفتاح): موديل فشل ما بيوقفش موديل تاني
        # على نفس المزود، ومفتاح مرفوض ما بيوقفش مفتاح تاني.
        self._cooldowns: dict[tuple[str, str, str], dict] = {}
        # سجل محاولة لكل نداء upstream — مش إحصاء مجمّع.
        self._attempts: "deque[dict]" = deque(maxlen=300)

    def key_id(self, pr) -> str:
        """بصمة قصيرة للمفتاح — للسجل والتبريد، مش المفتاح نفسه."""
        try:
            key = self.cfg.provider_key(pr)
        except Exception:                        # noqa: BLE001
            key = ""
        if not key:
            return "none"
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]

    def _scope(self, pr) -> tuple[str, str, str]:
        return (getattr(pr, "name", str(pr)), getattr(pr, "model", ""),
                self.key_id(pr))

    def _mark_success(self, provider, model: str = "") -> None:
        name = getattr(provider, "name", str(provider))
        with self._lock:
            h = self._health.setdefault(name, {"failures": 0})
            h.update({"failures": 0, "cooldown_until": 0.0,
                      "last_error": "", "last_success": time.time()})
            scope = (name, model or getattr(provider, "model", ""),
                     self.key_id(provider) if not isinstance(provider, str) else "")
            self._cooldowns.pop(scope, None)

    def _mark_failure(self, provider, error: Exception,
                      model: str = "") -> None:
        name = getattr(provider, "name", str(provider))
        key_id = "none" if isinstance(provider, str) else self.key_id(provider)
        model = model or getattr(provider, "model", "")
        wait = 0.0
        if isinstance(error, ProviderHTTPError) and error.retry_after:
            wait = min(900.0, error.retry_after)
        with self._lock:
            h = self._health.setdefault(name, {"failures": 0})
            failures = int(h.get("failures", 0)) + 1
            base = min(120.0, 2.0 ** min(failures, 6))
            cooldown = max(base, wait)
            h.update({"failures": failures,
                      "cooldown_until": time.time() + cooldown,
                      "last_error": str(error)[:300]})
            row = self._cooldowns.setdefault((name, model, key_id),
                                             {"failures": 0})
            row["failures"] = int(row.get("failures", 0)) + 1
            row["cooldown_until"] = time.time() + cooldown
            row["last_error"] = str(error)[:300]
            row["retry_after"] = wait

    def cooling(self, pr) -> float:
        """الثواني الباقية في تبريد النطاق ده (٠ = مش مبرّد)."""
        with self._lock:
            row = self._cooldowns.get(self._scope(pr))
            if not row:
                return 0.0
            return max(0.0, float(row.get("cooldown_until", 0)) - time.time())

    def attempts(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return list(self._attempts)[-limit:][::-1]

    def _note_attempt(self, pr, ok: bool, started: float, answered: bool,
                      code: str = "") -> None:
        with self._lock:
            self._attempts.append({
                "at": time.time(),
                "provider": getattr(pr, "name", str(pr)),
                "model": getattr(pr, "model", ""),
                "key_id": self.key_id(pr),
                "ok": bool(ok),
                "answered": bool(answered),
                "code": code,
                "latency_ms": int((time.time() - started) * 1000),
            })

    def health_snapshot(self) -> dict:
        now = time.time()
        with self._lock:
            return {name: {"state": "cooldown" if h.get("cooldown_until", 0) > now else
                           ("healthy" if h.get("last_success") else "unknown"),
                           "consecutive_failures": int(h.get("failures", 0)),
                           "retry_in_seconds": max(0, round(h.get("cooldown_until", 0) - now)),
                           "last_error": h.get("last_error", ""),
                           "last_success": h.get("last_success")}
                    for name, h in self._health.items()}

    def _policy_names(self, task: str):
        if self.policy is None:
            return None
        names = self.policy(task)
        return set(names) if names is not None else None

    def chain_for(self, task: str = "chat",
                  only: "set[str] | None" = None) -> list[ProviderCfg]:
        allowed = self._policy_names(task)
        if allowed is not None:
            only = allowed if only is None else (set(only) & allowed)
        preferred = self.cfg.routes.get(task) or self.cfg.routes.get("chat")
        pool = [p for p in self.cfg.providers if only is None or p.name in only] \
            if only is not None else list(self.cfg.providers)
        ordered = sorted(pool,
                         key=lambda p: (0 if p.name == preferred else 1,
                                        -self.provider_score(p)))
        now = time.time()
        ready = [p for p in ordered
                 if self.cooling(p) <= 0
                 and self._health.get(p.name, {}).get("cooldown_until", 0) <= now]
        # Never deadlock the agent when every provider is cooling down: probe
        # them in preference order and rebuild health from the live result.
        return self._prefer_embedded(ready or ordered)

    def _prefer_embedded(self, ordered: list[ProviderCfg]) -> list[ProviderCfg]:
        """المحرك المدمج الأول لو محركه وموديله موجودين فعلًا.

        العيب اللي اتقفل (2026-12-23، مقيس على ويندوز): البرنامج كان بينزّل
        الموديل في مجلده بنجاح (4.68 جيجا، بصمة مطابقة)، وبعدين الشات يروح على
        أولاما اللي مش متثبّت — فالمحرك اللي جوّه التطبيق عمره ما اشتغل، والرد
        كان «مش قادر أوصل للمحرك (Ollama)». القاعدة هنا: لو llama.cpp والموديل
        موجودين، المحرك المدمج أول واحد، وأي مزود تاني يبقى احتياطي.
        """
        try:
            from pathlib import Path as _P
            from .engine_local import EnginePaths, available
            root = getattr(self.cfg, "app_root", None) or _P(self.cfg.data_dir).parent
            ok, _why = available(EnginePaths(_P(root)))
        except Exception:                          # noqa: BLE001
            return ordered
        if not ok:
            return ordered
        embedded = [p for p in ordered
                    if str(getattr(p, "kind", "") or "").lower() == "embedded"]
        if not embedded:
            embedded = [ProviderCfg(name="embedded", base_url="", model="",
                                    kind="embedded", timeout=600.0)]
        rest = [p for p in ordered
                if str(getattr(p, "kind", "") or "").lower() != "embedded"]
        return embedded + rest

    def discover_models(self, provider: ProviderCfg) -> list[str]:
        data = _get(f"{provider.base_url}/models",
                    self.cfg.provider_key(provider), min(provider.timeout, 15))
        return [m.get("id", "") for m in data.get("data", [])]

    def chat(self, messages: list[dict], task: str = "chat",
             model: str | None = None, only=None) -> str:
        errors: list[str] = []
        providers = self.chain_for(task, only=only)
        if not providers:
            # فشل مغلق: مفيش مزود جائز = رفض، مش رجوع لكل المزودين.
            raise ProviderError("مفيش مزود جائز لهذا الطلب حسب سياسة الخصوصية")
        for pr in providers:
            started = time.time()
            try:
                text = self._chat_one(pr, messages, model or pr.model)
                self._mark_success(pr.name)
                self._record_outcome(pr, True, time.time() - started, len(text))
                self.last_used = pr.name
                return text
            except Exception as e:
                self._mark_failure(pr.name, e)
                self._record_outcome(pr, False, time.time() - started, 0)
                errors.append(redact(f"{pr.name}: {e}"))
        raise ProviderError(redact("كل المزودين فشلوا: " + " | ".join(errors)))

    def _embedded(self):
        """المحرك المدمج: في نفس العملية، بلا منفذ وبلا عملية تانية.

        بيتبني مرة واحدة وبعدين بيتخزن. أي فشل بيطلع `EngineUnavailable`
        برسالة بتقول السبب والمجلد — ما بيقولش «شغال» وهو مش شغال.
        """
        eng = getattr(self, "_embedded_engine", None)
        if eng is None:
            from pathlib import Path as _P
            from .engine_local import EnginePaths, EngineServer
            root = getattr(self.cfg, "app_root", None) or _P(self.cfg.data_dir).parent
            eng = EngineServer(EnginePaths(_P(root)))
            self._embedded_engine = eng
        return eng

    def _chat_one(self, pr: ProviderCfg, messages: list[dict], model: str) -> str:
        try:
            kind = (getattr(pr, "kind", "openai") or "openai").lower()
            if kind == "embedded":
                out = self._embedded().chat(messages)
                self.last_usage = out.get("usage") or {}
                self.last_timings = out.get("timings") or {}
                self.last_finish_reason = out.get("finish_reason") or ""
                self.last_max_tokens = out.get("max_tokens")
                return out.get("content", "")
            if self.transport is not None:
                return self.transport(pr, messages, False)
            data = _post(f"{pr.base_url}/chat/completions",
                         {"model": model, "messages": messages, "stream": False},
                         self.cfg.provider_key(pr), pr.timeout)
            try:
                content = data["choices"][0]["message"]["content"]
                if not isinstance(content, str):
                    raise TypeError("message.content مش نص")
                return content
            except (KeyError, IndexError, TypeError) as e:
                raise ProviderError(f"رد غير متوقع من {pr.name}: {str(data)[:200]}") from e
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"{pr.name}: {e}") from e

    def stream(self, messages: list[dict], task: str = "chat") -> Iterator[str]:
        """Streaming with fallback to the next provider if one fails to start."""
        errors: list[str] = []
        providers = self.chain_for(task)
        if not providers:
            raise ProviderError("مفيش أي مزود موديل متضبط في config.toml")
        for pr in providers:
            try:
                yield from self._stream_one(pr, messages)
                self._mark_success(pr.name)
                self.last_used = pr.name
                return
            except Exception as e:
                self._mark_failure(pr.name, e)
                errors.append(f"{pr.name}: {e}")
        raise ProviderError("كل المزودين فشلوا: " + " | ".join(errors))

    def _stream_one(self, pr: ProviderCfg, messages: list[dict]) -> Iterator[str]:
        if self.transport is not None:
            yield self.transport(pr, messages, True)
            return
        payload = {"model": pr.model, "messages": messages, "stream": True}
        key = self.cfg.provider_key(pr)
        req = urllib.request.Request(
            f"{pr.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {key}"} if key else {})},
            method="POST")
        try:
            resp = urllib.request.urlopen(req, timeout=pr.timeout)
        except (urllib.error.URLError, TimeoutError) as e:
            raise ProviderError(f"{pr.name}: {e}") from e
        with resp:
            for raw in resp:
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                    delta = chunk["choices"][0]["delta"].get("content", "")
                except (json.JSONDecodeError, KeyError, IndexError):
                    continue
                if delta:
                    yield delta


# ================= v0.5: native tool-calling + learning router =================
import random as _random


def _retryable(exc: Exception) -> bool:
    text = str(exc)
    return any(code in text for code in ("429", "500", "502", "503", "504",
                                         "timed out", "Timeout", "temporarily"))


def to_anthropic(messages: list[dict], tools: list[dict] | None):
    """Convert internal OpenAI-style messages/tools to Anthropic Messages API."""
    system_parts, out = [], []
    for m in messages:
        role, content = m.get("role"), m.get("content", "")
        if role == "system":
            system_parts.append(str(content))
        elif role == "tool":
            out.append({"role": "user", "content": [{
                "type": "tool_result", "tool_use_id": m.get("tool_call_id", "call"),
                "content": str(content)}]})
        elif role == "assistant" and m.get("tool_calls"):
            blocks = []
            if content:
                blocks.append({"type": "text", "text": str(content)})
            for tc in m["tool_calls"]:
                fn = tc.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                blocks.append({"type": "tool_use", "id": tc.get("id", "call"),
                               "name": fn.get("name", ""), "input": args})
            out.append({"role": "assistant", "content": blocks})
        else:
            out.append({"role": "assistant" if role == "assistant" else "user",
                        "content": content if isinstance(content, list) else str(content)})
    anth_tools = []
    for t in tools or []:
        fn = t.get("function", t)
        anth_tools.append({"name": fn["name"], "description": fn.get("description", ""),
                           "input_schema": fn.get("parameters") or
                           {"type": "object", "properties": {}}})
    return "\n".join(system_parts), out, anth_tools


def from_anthropic(data: dict) -> dict:
    text_parts, calls = [], []
    for block in data.get("content", []):
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))
        elif block.get("type") == "tool_use":
            calls.append({"id": block.get("id", "call"), "type": "function",
                          "function": {"name": block.get("name", ""),
                                       "arguments": json.dumps(block.get("input") or {},
                                                               ensure_ascii=False)}})
    return {"content": "".join(text_parts), "tool_calls": calls,
            "usage": data.get("usage", {})}


def from_openai(data: dict) -> dict:
    msg = data["choices"][0]["message"]
    return {"content": msg.get("content") or "",
            "tool_calls": msg.get("tool_calls") or [],
            "usage": data.get("usage", {})}


# ============ v1.0.7: internal (OpenAI-style) -> Ollama native messages ==========
# /api/chat wants function.arguments as a JSON *object* and pairs a tool
# result by tool_name. The internal representation is OpenAI's: arguments is
# a JSON string and a tool result carries tool_call_id. Sending the internal
# form to /api/chat makes Ollama answer
#   HTTP 400 {"error":"Value looks like object, but can't find closing '}' symbol"}
# on the request that follows a tool call. Convert at the Ollama boundary only.
from collections import deque as _deque

_OLLAMA_NOTES: "_deque[str]" = _deque(maxlen=50)


def ollama_convert_notes() -> list[str]:
    """Diagnostics from recent conversions (bounded, newest last)."""
    return list(_OLLAMA_NOTES)


def _note(text: str) -> None:
    _OLLAMA_NOTES.append(text)


def _ollama_arguments(raw) -> dict:
    """Return a JSON object for function.arguments, never a string.

    A string that cannot be parsed, or that parses to a non-object, becomes
    {} with a diagnostic: a value starting with "{" must never reach
    /api/chat.
    """
    if isinstance(raw, dict):
        return raw
    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            obj = json.loads(text)
        except Exception:
            _note("arguments غير قابلة للتحليل؛ أُرسلت ككائن فارغ")
            return {}
        if isinstance(obj, dict):
            return obj
        _note("arguments ليست كائن JSON؛ أُرسلت ككائن فارغ")
        return {}
    _note(f"arguments بنوع غير متوقع ({type(raw).__name__})؛ أُرسلت ككائن فارغ")
    return {}


def _ollama_content(content) -> tuple[str, list[str]]:
    """OpenAI-style content (string or parts) -> (text, base64 images)."""
    if content is None:
        return "", []
    if isinstance(content, str):
        return content, []
    if isinstance(content, list):
        texts, images = [], []
        for part in content:
            if not isinstance(part, dict):
                continue
            kind = part.get("type")
            if kind == "text":
                texts.append(str(part.get("text", "")))
            elif kind in ("image_url", "input_image"):
                url = part.get("image_url")
                if isinstance(url, dict):
                    url = url.get("url", "")
                url = str(url or "")
                if url.startswith("data:"):
                    b64 = url.split(",", 1)[1] if "," in url else ""
                    if b64:
                        images.append(b64)
                    else:
                        _note("صورة data: بدون بيانات؛ أُسقطت")
                elif url:
                    _note("رابط صورة خارجي غير مدعوم في صيغة Ollama الأصلية؛ أُسقط")
        return "\n".join(t for t in texts if t), images
    return str(content), []


def to_ollama_messages(messages: list[dict]) -> list[dict]:
    """Convert internal OpenAI-style messages to Ollama native /api/chat form.

    1. function.arguments: JSON string -> JSON object.
    2. tool result: {"role":"tool","tool_name":<name>,...}, name derived from
       the matching tool_call_id (falling back to the single preceding call).
       A result that cannot be named is sent as a labelled user message so
       the data is kept and the request never breaks.
    3. content parts -> content string + images[] (base64).
    The internal representation and the OpenAI/Anthropic paths are untouched.
    """
    out: list[dict] = []
    names_by_id: dict[str, str] = {}
    last_names: list[str] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role", "user")
        if role == "tool":
            text, _ = _ollama_content(m.get("content"))
            name = names_by_id.get(str(m.get("tool_call_id") or "")) \
                or str(m.get("name") or "")
            if not name and len(last_names) == 1:
                name = last_names[0]
            if name:
                out.append({"role": "tool", "tool_name": name, "content": text})
            else:
                _note("نتيجة أداة بلا اسم مطابق؛ أُرسلت كرسالة مستخدم موسومة")
                out.append({"role": "user",
                            "content": "نتيجة أداة غير موثوقة (بيانات فقط):\n" + text})
            continue
        text, images = _ollama_content(m.get("content"))
        msg: dict = {"role": role if role in ("system", "user", "assistant") else "user",
                     "content": text}
        if images:
            msg["images"] = images
        calls = m.get("tool_calls") or []
        if role == "assistant" and calls:
            converted, names = [], []
            for i, tc in enumerate(calls):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                if not name:
                    _note("استدعاء أداة بلا اسم؛ أُسقط من الرسالة")
                    continue
                call = {"type": "function",
                        "function": {"index": i, "name": name,
                                     "arguments": _ollama_arguments(fn.get("arguments"))}}
                if tc.get("id"):
                    call["id"] = tc["id"]
                    names_by_id[str(tc["id"])] = name
                converted.append(call)
                names.append(name)
            if converted:
                msg["tool_calls"] = converted
            last_names = names
        else:
            last_names = []
        out.append(msg)
    return out


def _router_record_outcome(self, pr, ok: bool, latency: float, chars: int) -> None:
    with self._lock:
        st = self._stats.setdefault(pr.name, {"calls": 0, "ok": 0, "latency_ema": 0.0,
                                              "chars": 0, "cost_usd": 0.0})
        st["calls"] += 1
        st["ok"] += 1 if ok else 0
        st["latency_ema"] = latency if st["calls"] == 1 else \
            0.7 * st["latency_ema"] + 0.3 * latency
        st["chars"] += chars
        rate = float(getattr(pr, "cost_per_1k_chars", 0.0) or 0.0)
        st["cost_usd"] = round(st.get("cost_usd", 0.0) + chars / 1000.0 * rate, 6)
        if self._stats_path:
            try:
                self._stats_path.parent.mkdir(parents=True, exist_ok=True)
                self._stats_path.write_text(json.dumps(self._stats, ensure_ascii=False),
                                            encoding="utf-8")
            except Exception:
                pass


def _router_provider_score(self, pr) -> float:
    """Learned score: reliability first, then latency, then cost."""
    st = self._stats.get(pr.name)
    if not st or not st.get("calls"):
        return 0.5  # unknown: neutral, preferred route still wins ties
    reliability = st["ok"] / st["calls"]
    latency_penalty = min(0.3, st.get("latency_ema", 0) / 100.0)
    cost_penalty = min(0.2, float(getattr(pr, "cost_per_1k_chars", 0.0) or 0.0) * 10)
    return reliability - latency_penalty - cost_penalty


def _router_stats_snapshot(self) -> dict:
    snap = {name: {**st, "reliability": round(st["ok"] / st["calls"], 3)
                   if st.get("calls") else None,
                   "latency_ema_s": round(st.get("latency_ema", 0), 3)}
            for name, st in self._stats.items()}
    if getattr(self, "_stats_error", ""):
        # مش بنخبي السبب: اللي بيقرا اللقطة يعرف إن الأرقام ناقصة وليه.
        snap["_stats_error"] = self._stats_error
    return snap


def _post_headers(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json", **headers},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")[:300] if e.fp else ""
        raise ProviderHTTPError(redact(f"{url}: HTTP {e.code} {body}"),
                                e.code, body, url) from e
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        raise ProviderError(redact(f"{url}: {e}")) from e


def _router_chat_tools_one(self, pr, messages, tools, model):
    kind = (getattr(pr, "kind", "openai") or "openai").lower()
    if kind == "embedded":
        # نفس الشكل الداخلي رايح وجاي: {content, tool_calls}. التحويل للبرومبت
        # بيحصل جوّه المحرك، والتحليل بيرجّع الشكل الداخلي — ما بيتسربش حاجة.
        out = self._embedded().chat(messages, tools)
        # أرقام المحرك لازم تتسجل على المسار ده كمان: الشات بيمشي على
        # chat_tools مش على chat، فكانت usage/timings بترجع فاضية.
        self.last_usage = out.get("usage") or {}
        self.last_timings = out.get("timings") or {}
        self.last_finish_reason = out.get("finish_reason") or ""
        self.last_max_tokens = out.get("max_tokens")
        return out
    key = self.cfg.provider_key(pr)
    if kind == "anthropic":
        system, msgs, anth_tools = to_anthropic(messages, tools)
        payload = {"model": model, "max_tokens": 4096, "messages": msgs}
        if system:
            payload["system"] = system
        if anth_tools:
            payload["tools"] = anth_tools
        data = _post_headers(f"{pr.base_url}/v1/messages", payload,
                             {"x-api-key": key, "anthropic-version": "2023-06-01"},
                             pr.timeout)
        return from_anthropic(data)
    if kind == "ollama":
        base = pr.base_url.removesuffix("/v1")
        num_ctx = int(getattr(pr, "num_ctx", 0) or
                      getattr(self.cfg, "context_budget_tokens", 12000))
        payload = {"model": model, "messages": to_ollama_messages(messages),
                   "stream": False,
                   "options": {"num_ctx": max(1024, min(num_ctx, 262144))},
                   "keep_alive": "10m"}
        if tools:
            payload["tools"] = tools
        data = _post_headers(f"{base}/api/chat", payload, {}, pr.timeout)
        msg = data.get("message", {})
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function", {})
            args = fn.get("arguments") or {}
            calls.append({"id": tc.get("id") or f"call_{i}", "type": "function",
                          "function": {"name": fn.get("name", ""),
                                       "arguments": args if isinstance(args, str)
                                       else json.dumps(args, ensure_ascii=False)}})
        return {"content": msg.get("content") or "", "tool_calls": calls, "usage": {}}
    payload = {"model": model, "messages": messages, "stream": False}
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    data = _post(f"{pr.base_url}/chat/completions", payload, key, pr.timeout)
    return from_openai(data)


def _router_chat_tools(self, messages, tools=None, task="chat", model=None,
                       retries: int = 2, only=None) -> dict:
    """Native tool-calling with retry (backoff+jitter) and provider fallback.

    Mock transports returning plain text keep working: content=text, no calls
    (the loop then applies the legacy JSON protocol).
    """
    errors = []
    last_exc: Exception | None = None
    providers = self.chain_for(task, only=only)
    if not providers:
        raise ProviderError("مفيش أي مزود موديل متضبط في config.toml")
    for pr in providers:
        for attempt in range(retries + 1):
            started = time.time()
            try:
                if self.transport is not None:
                    raw = self.transport(pr, messages, False)
                    result = raw if isinstance(raw, dict) else \
                        {"content": str(raw), "tool_calls": [], "usage": {}}
                else:
                    use_tools = None if pr.name in self._no_tools else tools
                    result = self._chat_tools_one(pr, messages, use_tools, model or pr.model)
                self._mark_success(pr, model or pr.model)
                self._note_attempt(pr, True, started, True)
                self._record_outcome(pr, True, time.time() - started,
                                     len(result.get("content", "")))
                self.last_used = pr.name
                result["provider"] = pr.name
                return result
            except Exception as e:
                self._record_outcome(pr, False, time.time() - started, 0)
                if tools and _tools_unsupported(e) and pr.name not in self._no_tools:
                    # Auto-detect: model/provider rejects tool-calling.
                    # Remember it and retry this provider tool-less; the
                    # loop's legacy JSON protocol then drives tools.
                    self._no_tools.add(pr.name)
                    try:
                        result = self._chat_tools_one(
                            pr, messages, None, model or pr.model) \
                            if self.transport is None else \
                            {"content": str(self.transport(pr, messages, False)),
                             "tool_calls": [], "usage": {}}
                        self._mark_success(pr, model or pr.model)
                        self._note_attempt(pr, True, started, True,
                                           "tools_unsupported")
                        self.last_used = pr.name
                        result["provider"] = pr.name
                        result["tools_unsupported"] = True
                        return result
                    except Exception as e2:
                        e = e2
                if attempt < retries and _retryable(e):
                    time.sleep(min(8.0, (2 ** attempt) + _random.uniform(0, 0.5)))
                    continue
                self._mark_failure(pr, e, model or pr.model)
                self._note_attempt(pr, False, started,
                                   isinstance(e, ProviderHTTPError),
                                   str(getattr(e, "status", "") or type(e).__name__))
                errors.append(redact(f"{pr.name}: {e}"))
                last_exc = e
                break
    raise _chain_error(errors, last_exc)


Router._record_outcome = _router_record_outcome
Router.provider_score = _router_provider_score
Router.stats_snapshot = _router_stats_snapshot
Router._chat_tools_one = _router_chat_tools_one
Router.chat_tools = _router_chat_tools


def _chain_error(errors: list[str], last: Exception | None) -> ProviderError:
    """Final chain failure, keeping the HTTP status when the provider answered."""
    text = redact("كل المزودين فشلوا: " + " | ".join(errors))
    if isinstance(last, ProviderHTTPError):
        return ProviderHTTPError(text, last.status, last.body, last.url)
    return ProviderError(text)


def _tools_unsupported(exc: Exception) -> bool:
    text = str(exc).lower()
    # A message-shape rejection (v1.0.7 bug signature) is our defect, not a
    # provider without tool support: never degrade silently on it.
    if "looks like object" in text or "closing '}'" in text:
        return False
    return ("tool" in text and any(s in text for s in (
        "not support", "unsupported", "does not support", "unknown field",
        "invalid", "400"))) or "tool_choice" in text


def _router_stream_tools(self, messages, tools=None, task="chat", model=None,
                         only=None):
    """Stream provider events: {type: content|tool_call|done, ...}.

    Ollama native NDJSON and OpenAI-compatible SSE are parsed for real;
    Anthropic falls back to one non-streamed result emitted as events.
    Tool-call argument fragments accumulate per index and emit complete.
    """
    providers = self.chain_for(task, only=only)
    if not providers:
        raise ProviderError("مفيش أي مزود موديل متضبط في config.toml")
    errors = []
    last_exc: Exception | None = None
    for pr in providers:
        try:
            yield from self._stream_tools_one(pr, messages, tools,
                                              model or pr.model)
            self._mark_success(pr.name)
            self.last_used = pr.name
            yield {"type": "done", "provider": pr.name}
            return
        except Exception as e:
            self._mark_failure(pr.name, e)
            errors.append(redact(f"{pr.name}: {e}"))
            last_exc = e
    raise _chain_error(errors, last_exc)


def _router_stream_tools_one(self, pr, messages, tools, model):
    kind = (getattr(pr, "kind", "openai") or "openai").lower()
    if self.transport is not None:
        raw = self.transport(pr, messages, True)
        result = raw if isinstance(raw, dict) else {
            "content": str(raw), "tool_calls": []}
        if result.get("content"):
            yield {"type": "content", "text": result["content"]}
        for tc in result.get("tool_calls") or []:
            yield {"type": "tool_call", "tool_call": tc}
        return
    if kind == "anthropic":
        result = self._chat_tools_one(pr, messages, tools, model)
        if result.get("content"):
            yield {"type": "content", "text": result["content"]}
        for tc in result.get("tool_calls") or []:
            yield {"type": "tool_call", "tool_call": tc}
        return
    key = self.cfg.provider_key(pr)
    if kind == "ollama":
        base = pr.base_url.removesuffix("/v1")
        num_ctx = int(getattr(pr, "num_ctx", 0) or
                      getattr(self.cfg, "context_budget_tokens", 12000))
        payload = {"model": model, "messages": to_ollama_messages(messages),
                   "stream": True,
                   "options": {"num_ctx": max(1024, min(num_ctx, 262144))}}
        if tools and pr.name not in self._no_tools:
            payload["tools"] = tools
        url, headers = f"{base}/api/chat", {}
    else:
        payload = {"model": model, "messages": messages, "stream": True}
        if tools and pr.name not in self._no_tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        url = f"{pr.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {key}"} if key else {}
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=pr.timeout)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")[:300] if e.fp else ""
        raise ProviderError(redact(f"{url}: HTTP {e.code} {body}")) from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise ProviderError(redact(f"{url}: {e}")) from e
    pending: dict[int, dict] = {}
    with resp:
        for raw in resp:
            line = raw.decode("utf-8", "ignore").strip()
            if not line:
                continue
            if kind != "ollama":
                if not line.startswith("data:"):
                    continue
                line = line[5:].strip()
                if line == "[DONE]":
                    break
            try:
                chunk = json.loads(line)
            except json.JSONDecodeError:
                continue
            if kind == "ollama":
                msg = chunk.get("message", {})
                if msg.get("content"):
                    yield {"type": "content", "text": msg["content"]}
                for i, tc in enumerate(msg.get("tool_calls") or []):
                    fn = tc.get("function", {})
                    args = fn.get("arguments") or {}
                    yield {"type": "tool_call", "tool_call": {
                        "id": tc.get("id") or f"call_{i}", "type": "function",
                        "function": {"name": fn.get("name", ""),
                                     "arguments": args if isinstance(args, str)
                                     else json.dumps(args, ensure_ascii=False)}}}
            else:
                try:
                    delta = chunk["choices"][0].get("delta", {})
                except (KeyError, IndexError, TypeError):
                    continue
                if delta.get("content"):
                    yield {"type": "content", "text": delta["content"]}
                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index", 0))
                    cur = pending.setdefault(idx, {
                        "id": tc.get("id", f"call_{idx}"), "type": "function",
                        "function": {"name": "", "arguments": ""}})
                    fn = tc.get("function", {})
                    cur["function"]["name"] += fn.get("name", "") or ""
                    cur["function"]["arguments"] += fn.get("arguments", "") or ""
    for idx in sorted(pending):
        yield {"type": "tool_call", "tool_call": pending[idx]}


Router.stream_tools = _router_stream_tools
Router._stream_tools_one = _router_stream_tools_one
