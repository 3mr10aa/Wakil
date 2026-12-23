"""فحص الموديل جوّه التطبيق: يردّ؟ وينادي أداة؟

قرار أمرو: مفيش موديل يتسمّى «الأقوى» قبل ما يشتغل فعلاً. والجهاز اللي بيتحقق
عليه هو جهازه، فالتطبيق نفسه هو اللي يسأل السؤالين ويكتب النتيجة — مفيش أمر
يتكتب للمستخدم، ومفيش نافذة سودة.

الفحص **مقفول افتراضياً** (`model_probe_enabled = False`)، ومش بيتشغّل من نفسه
أبداً. اللي بيفتحه: طلب صريح من صاحب الجهاز (أو إعداد بيتفتح بعد قراره).
والموديل ما بينزلش من هنا — التنزيل شغله هو، والفحص بيشتغل على اللي متثبّت.
"""
from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

#: السؤال العادي. قصير، وجوابه ما بيتخزّنش — بنقيس إن الموديل ردّ ولا لأ.
PLAIN_PROMPT = "جاوب في سطر واحد: إيه عاصمة مصر؟"

#: أداة بسيطة جداً، عشان الفحص يقيس «بينادي أداة» مش «بيفهم».
PROBE_TOOL = {
    "type": "function",
    "function": {
        "name": "get_time",
        "description": "يرجّع الوقت الحالي على جهاز المستخدم",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}
TOOL_PROMPT = "كام الساعة دلوقتي؟ استخدم الأداة get_time."


class ProbeError(RuntimeError):
    """الفحص نفسه مش قادر يشتغل — بيتقال كسطر واحد."""


def _post(url: str, payload: dict, timeout: float = 120.0) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:   # noqa: S310
        return json.loads(resp.read().decode("utf-8", "replace"))


def engine_call(base_url: str, messages: list[dict],
                tools: list[dict] | None = None, model: str = "") -> dict:
    """نداء واحد للمحرك اللي إحنا شغّالينه، بصيغة OpenAI اللي بيعرضها."""
    payload: dict = {"messages": messages, "stream": False}
    if model:
        payload["model"] = model
    if tools:
        payload["tools"] = tools
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = url + "/chat/completions"
    return _post(url, payload)


def _tool_called(data: dict) -> str:
    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        return ""
    for call in (message.get("tool_calls") or []):
        name = ((call or {}).get("function") or {}).get("name", "")
        if name:
            return str(name)
    return ""


def _reply_text(data: dict) -> str:
    try:
        return str(data["choices"][0]["message"].get("content") or "")
    except (KeyError, IndexError, TypeError):
        return ""


def probe(call, model: str, timeout_note: str = "") -> dict:
    """سؤالين على الموديل المتثبّت: ردّ عادي، واستدعاء أداة.

    ``call`` دالة بمقاس (messages, tools) ترجّع رد المحرك. بتتحقن في التستات،
    وفي التطبيق بتبقى `engine_call` على محركنا.
    """
    started = time.time()
    out = {"model": model, "at": int(started), "plain_ok": False,
           "tools_ok": False, "tool_name": "", "plain_chars": 0,
           "seconds": 0.0, "verdict": "لم يشتغل", "note": timeout_note}
    try:
        plain = call([{"role": "user", "content": PLAIN_PROMPT}], None)
        text = _reply_text(plain).strip()
        out["plain_ok"] = bool(text)
        out["plain_chars"] = len(text)
    except Exception as exc:                             # noqa: BLE001
        out["verdict"] = "مردّش"
        out["note"] = f"السؤال العادي فشل: {type(exc).__name__}"
        out["seconds"] = round(time.time() - started, 1)
        return out
    try:
        tooled = call([{"role": "user", "content": TOOL_PROMPT}], [PROBE_TOOL])
        name = _tool_called(tooled)
        out["tool_name"] = name
        out["tools_ok"] = name == PROBE_TOOL["function"]["name"]
    except Exception as exc:                             # noqa: BLE001
        out["note"] = f"نداء الأداة فشل: {type(exc).__name__}"
    out["seconds"] = round(time.time() - started, 1)
    if out["plain_ok"] and out["tools_ok"]:
        out["verdict"] = "بيردّ وبينادي أداة"
    elif out["plain_ok"]:
        out["verdict"] = "بيردّ، وما ناداش الأداة"
    else:
        out["verdict"] = "مردّش"
    return out


def save(cfg, result: dict) -> Path:
    path = Path(cfg.data_dir) / "model-probe.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    return path


def last(cfg) -> dict | None:
    """آخر نتيجة محفوظة، أو None لو مفيش فحص حصل. الغياب مش خطأ."""
    path = Path(cfg.data_dir) / "model-probe.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
