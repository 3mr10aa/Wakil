"""First-run setup wizard — standalone, localhost-only, no server.py changes.

Run:  python -m agent.wizard [--force] [--cli] [--port 8765] [--no-browser]

Why standalone: the installer runs this BEFORE the agent starts, on the same
port the agent will use (8765). When the wizard finishes it exits, the
installer starts the agent, and the wizard page (still open in the browser)
polls /api/health and redirects itself to the agent UI. That keeps the main
server free of setup/secret-writing endpoints — a much smaller attack surface
for the long-running process.

Security: binds 127.0.0.1 only, rejects non-local Host headers (DNS
rebinding) and cross-site Origins, every POST needs a per-run random token
embedded in the page plus a JSON content type, and the page is served
under a strict nonce CSP (no unsafe-inline, no inline handlers). The
pairing code minted here is the one local path to an ``owner`` device;
ordinary pairing through the agent API mints ``trusted``.
Secrets (email app-password, Telegram token) are written ONLY to .env, which
is gitignored; config.toml gets non-secret settings only. Status responses
never echo secret values back — only "configured: true/false".

Amr never edits config files: this wizard writes config.toml + .env for him.
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Recommended for i5 gen5 / 8GB RAM / Quadro 2GB:
# qwen2.5:3b (~1.9GB Q4) — Arabic is far stronger than llama3.2:3b (whose
# Arabic is weak), fits comfortably in 8GB with room for Windows + browser,
# and runs at usable speed on an old i5 even with only partial GPU offload
# into 2GB VRAM. nomic-embed-text (~274MB) powers semantic memory.
from .models_catalog import BALANCED_MODEL, CATALOG, OPEN_MODEL, PRIMARY_CHOICES
RECOMMENDED_MODEL = BALANCED_MODEL
EMBED_MODEL = "nomic-embed-text"
MODEL_CHOICES = PRIMARY_CHOICES + ("llama3.2:3b",)
OLLAMA_BASE = "http://localhost:11434"
FLAG_NAME = ".wizard-done"

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TELEGRAM_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
_CHAT_ID_RE = re.compile(r"^-?\d+$")
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-]+$")
_SAFE_ENV_RE = re.compile(r"^[A-Za-z0-9@.:/_+\-]+$")


# ---------------------------------------------------------------- pure logic
def flag_path(root: Path) -> Path:
    return root / "data" / FLAG_NAME


def needs_wizard(root: Path) -> bool:
    return not flag_path(root).is_file()


def validate_payload(p: dict) -> list[str]:
    """Return Arabic error messages; empty list = valid. All fields optional."""
    errors: list[str] = []
    model = str(p.get("model", "")).strip()
    if model and model not in MODEL_CHOICES:
        errors.append(f"موديل غير معروف: {model}")
    email = str(p.get("email", "")).strip()
    email_pw = str(p.get("email_password", ""))
    if email and not _EMAIL_RE.match(email):
        errors.append("صيغة الإيميل غير صحيحة.")
    if email and not email_pw:
        errors.append("كتبت إيميل من غير كلمة سر التطبيق — املأها أو امسح الإيميل.")
    if email_pw and not email:
        errors.append("كتبت كلمة سر من غير إيميل.")
    for key, label in (("imap_host", "IMAP"), ("smtp_host", "SMTP")):
        host = str(p.get(key, "")).strip()
        if host and not _HOST_RE.match(host):
            errors.append(f"خادم {label} غير صالح.")
    token = str(p.get("telegram_token", "")).strip()
    chat_id = str(p.get("telegram_chat_id", "")).strip()
    if token and not _TELEGRAM_TOKEN_RE.match(token):
        errors.append("توكن Telegram شكله غلط — انسخه كاملاً من @BotFather.")
    if token and not chat_id:
        errors.append("توكن Telegram محتاج رقم الشات بتاعك معاه.")
    if chat_id and not _CHAT_ID_RE.match(chat_id):
        errors.append("رقم شات Telegram لازم يكون أرقاماً فقط.")
    if chat_id and not token:
        errors.append("رقم الشات من غير توكن Telegram لا يكفي.")
    return errors


def _env_value(value: str) -> str:
    value = value.strip()
    if _SAFE_ENV_RE.match(value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def merge_env_text(existing: str, updates: dict[str, str]) -> str:
    """Merge KEY=VALUE updates into .env text, preserving other lines."""
    lines = existing.splitlines()
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        key = stripped.split("=", 1)[0].strip() if "=" in stripped else ""
        if key in updates and not stripped.startswith("#"):
            out.append(f"{key}={_env_value(updates[key])}")
            seen.add(key)
        else:
            out.append(line)
    for key, value in updates.items():
        if key not in seen:
            out.append(f"{key}={_env_value(value)}")
    text = "\n".join(out).strip("\n")
    return text + "\n" if text else ""


def _set_agent_key(text: str, key: str, rendered: str) -> str:
    """Set key = rendered inside [agent], uncommenting or inserting as needed."""
    from .tomlwrite import toml_string
    raw = str(rendered).strip()
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        # every string value is re-escaped: a Windows path in here used to be
        # written with a raw backslash and made config.toml unreadable.
        rendered = toml_string(raw[1:-1])
    pattern = re.compile(rf"(?m)^#?\s*{re.escape(key)}\s*=.*$")
    # Only touch the first match that sits before any [[providers]] block,
    # so provider keys are never clobbered.
    head_end = text.find("[[providers]]")
    head = text if head_end == -1 else text[:head_end]
    tail = "" if head_end == -1 else text[head_end:]
    if pattern.search(head):
        head = pattern.sub(f"{key} = {rendered}", head, count=1)
    elif "[agent]" in head:
        head = head.replace("[agent]", f"[agent]\n{key} = {rendered}", 1)
    else:
        head = f"[agent]\n{key} = {rendered}\n\n" + head
    return head + tail


def patch_config_text(text: str, *, model: str = "", host: str = "",
                      telegram_enabled: bool | None = None,
                      insecure_lan: bool | None = None) -> str:
    """Patch non-secret settings in config.toml text, preserving the rest."""
    if not text.strip():
        text = (
            '[agent]\ndata_dir = "data"\nworkspace_dirs = ["workspace"]\n'
            'host = "127.0.0.1"\nport = 8765\nlanguage = "ar"\n\n'
            '[[providers]]\nname = "ollama"\n'
            'kind = "ollama"\nbase_url = "http://localhost:11434/v1"\nnum_ctx = 16384\n'
            f'model = "{RECOMMENDED_MODEL}"\n\n'
            '[routes]\nchat = "ollama"\nvision = "ollama"\ncode = "ollama"\n'
        )
    if model:
        # First model = "..." line belongs to the first [[providers]] entry.
        text, n = re.subn(r'(?m)^(\s*model\s*=\s*)"[^"]*"',
                          rf'\g<1>"{model}"', text, count=1)
        if n == 0:
            text += (f'\n[[providers]]\nname = "ollama"\n'
                     f'kind = "ollama"\nbase_url = "http://localhost:11434/v1"\nnum_ctx = 16384\nmodel = "{model}"\n')
    if host:
        text = _set_agent_key(text, "host", f'"{host}"')
    if insecure_lan is not None:
        # Serving plain HTTP beyond loopback is refused by the agent
        # unless the owner explicitly acknowledges it here (review §4.4).
        text = _set_agent_key(text, "insecure_lan",
                              "true" if insecure_lan else "false")
    if telegram_enabled is not None:
        text = _set_agent_key(text, "telegram_enabled",
                              "true" if telegram_enabled else "false")
    text = _set_agent_key(text, "embedding_model", f'"{EMBED_MODEL}"')
    return text


def apply_wizard(root: Path, payload: dict) -> dict:
    """Validate + write .env / config.toml / done-flag. Returns summary.

    Raises ValueError with Arabic messages on invalid input. Secret values
    are never included in the returned summary.
    """
    errors = validate_payload(payload)
    if errors:
        raise ValueError(" ".join(errors))
    root = Path(root)
    env_updates: dict[str, str] = {}
    email = str(payload.get("email", "")).strip()
    if email:
        env_updates["AGENT_EMAIL"] = email
        env_updates["AGENT_EMAIL_PASSWORD"] = str(payload["email_password"])
        env_updates["AGENT_IMAP_HOST"] = str(payload.get("imap_host", "")).strip() or "imap.gmail.com"
        env_updates["AGENT_SMTP_HOST"] = str(payload.get("smtp_host", "")).strip() or "smtp.gmail.com"
    token = str(payload.get("telegram_token", "")).strip()
    if token:
        env_updates["AGENT_TELEGRAM_TOKEN"] = token
        env_updates["AGENT_TELEGRAM_CHAT_ID"] = str(payload["telegram_chat_id"]).strip()

    env_path = root / ".env"
    existing = env_path.read_text(encoding="utf-8-sig") if env_path.is_file() else (
        "# أسرار وكيلي — الملف ده محلي فقط ومستثنى من Git. ما تبعتهوش لحد.\n")
    if env_updates:
        env_path.write_text(merge_env_text(existing, env_updates), encoding="utf-8")
    elif not env_path.is_file():
        env_path.write_text(existing, encoding="utf-8")

    cfg_path = root / "config.toml"
    cfg_text = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
    model = str(payload.get("model", "")).strip() or RECOMMENDED_MODEL
    host = "0.0.0.0" if payload.get("lan_access") else "127.0.0.1"
    cfg_path.write_text(
        patch_config_text(cfg_text, model=model, host=host,
                          telegram_enabled=bool(token) or None,
                          insecure_lan=bool(payload.get("lan_access"))),
        encoding="utf-8")

    flag = flag_path(root)
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text(time.strftime("%Y-%m-%dT%H:%M:%S\n"), encoding="utf-8")
    return {"ok": True, "model": model, "host": host,
            "insecure_lan": bool(payload.get("lan_access")),
            "email_configured": bool(email),
            "telegram_configured": bool(token)}


def configured_status(root: Path) -> dict:
    """Booleans only — never secret values (safe to show in the page)."""
    env_path = Path(root) / ".env"
    keys: set[str] = set()
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8-sig").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                k, v = s.split("=", 1)
                if v.strip():
                    keys.add(k.strip())
    return {"email_configured": "AGENT_EMAIL" in keys,
            "telegram_configured": "AGENT_TELEGRAM_TOKEN" in keys}


def check_models(fetch=None) -> dict:
    """Ask Ollama which models exist. fetch(url)->dict is injectable for tests."""
    if fetch is None:
        def fetch(url: str) -> dict:
            with urllib.request.urlopen(url, timeout=3) as resp:  # noqa: S310 local
                return json.loads(resp.read().decode("utf-8"))
    try:
        data = fetch(f"{OLLAMA_BASE}/api/tags")
        names = {str(m.get("name", "")).split(":")[0] + ":" +
                 (str(m.get("name", "")).split(":", 1)[1]
                  if ":" in str(m.get("name", "")) else "latest")
                 for m in data.get("models", [])}
        return {"ollama_up": True,
                "models": sorted(names),
                "recommended_present": RECOMMENDED_MODEL in names,
                "embed_present": any(n.startswith(EMBED_MODEL) for n in names)}
    except (urllib.error.URLError, OSError, ValueError):
        return {"ollama_up": False, "models": [],
                "recommended_present": False, "embed_present": False}


# ------------------------------------------------------------------- pulling
class Puller:
    """Background `ollama pull` with pollable status (pulls take minutes)."""

    def __init__(self, runner=None):
        self._runner = runner or (lambda model: subprocess.run(
            ["ollama", "pull", model], capture_output=True, text=True,
            timeout=3600))
        self._lock = threading.Lock()
        self.state: dict = {"running": False, "model": "", "done": False,
                            "ok": None, "message": ""}

    def start(self, model: str) -> dict:
        if model not in MODEL_CHOICES + (EMBED_MODEL,) and model not in {m["name"] for m in CATALOG}:
            return {"ok": False, "message": "موديل غير معروف."}
        with self._lock:
            if self.state["running"]:
                return {"ok": False, "message": "فيه تنزيل شغال بالفعل، استناه يخلص."}
            self.state = {"running": True, "model": model, "done": False,
                          "ok": None, "message": f"بينزّل {model}…"}
        threading.Thread(target=self._run, args=(model,), daemon=True).start()
        return {"ok": True, "message": self.state["message"]}

    def _run(self, model: str) -> None:
        try:
            result = self._runner(model)
            ok = getattr(result, "returncode", 1) == 0
            msg = f"اتنزّل {model} ✓" if ok else (
                f"تنزيل {model} فشل — اتأكد إن Ollama شغال والنت واصل، وجرب تاني.")
        except (OSError, subprocess.TimeoutExpired):
            ok, msg = False, "مش لاقي أمر ollama — ثبّت Ollama الأول من ollama.com."
        with self._lock:
            self.state = {"running": False, "model": model, "done": True,
                          "ok": ok, "message": msg}


# ---------------------------------------------------------------------- page
_PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>إعداد وكيلي — أول مرة</title><link rel="icon" href="/icon.png" type="image/png"><style nonce="__CSP_NONCE__">
body{font-family:system-ui,'Segoe UI',Tahoma,sans-serif;background:#0f1220;color:#eef;
margin:0;padding:24px;line-height:1.7}main{max-width:640px;margin:auto}
section{background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.14);
border-radius:16px;padding:18px 20px;margin:16px 0}h1{font-size:26px}h2{font-size:19px;margin:0 0 8px}
label{display:block;margin:10px 0 4px}input,select{width:100%;box-sizing:border-box;padding:10px;
border-radius:10px;border:1px solid #445;background:#171b30;color:#eef}
button{background:#5b8cff;color:#fff;border:0;border-radius:12px;padding:12px 22px;
font-size:16px;cursor:pointer;margin:6px 0 6px 8px}button.ghost{background:transparent;
border:1px solid #667;color:#cdd}.code{font-size:40px;letter-spacing:8px;text-align:center;
direction:ltr;font-weight:700}.hint{color:#aab;font-size:14px}.ok{color:#7e7}.bad{color:#f99}
#msg{white-space:pre-wrap}.auto-w{width:auto}a{color:#9bf}</style></head><body><main>
<h1>أهلاً يا عمرو 👋 دي أول مرة — نجهّز وكيلي في دقيقة</h1>
<p class="hint">كل اللي هتكتبه هنا بيتحفظ على جهازك بس. الأسرار بتروح لملف .env المحلي،
ومفيش حاجة بتتبعت بره. الخطوات الاختيارية تقدر تتخطاها وتكملها بعدين.</p>

<section><h2>١) الموديل المحلي</h2><div id="models">بنفحص Ollama…</div>
<label>الموديل الأساسي — لجهازك i7 جيل ثامن + Quadro P2000 4GB + رام 8GB</label>
<select id="model">
<option value="qwen2.5:7b" selected>Qwen2.5 7B — النسخة العادية (حوالي 4.7 جيجا)</option>
<option value="qwen3:4b">Qwen3 4B — المتوازن (~2.5GB، مريح على 8GB رام)</option>
<option value="richardyoung/qwen2.5-7b-instruct-abliterated">Qwen2.5 7B Abliterated — بلا رفض (حوالي 4.7 جيجا)</option>
<option value="qwen2.5:3b">Qwen2.5 3B — الخفيف السريع (~1.9GB)</option>
<option value="llama3.2:3b">llama3.2:3b (~2GB، عربي أضعف)</option></select>
<p class="hint">استراتيجية الموديلين: المتوازن لليومي والمفتوح الثقيل للمهام الصعبة، والراوتر يبدّل بينهم. موديل الذاكرة nomic-embed-text (~274MB) بيتنزّل مع أي اختيار.</p>
<button class="ghost" id="pull-btn">نزّل الموديل المختار + موديل الذاكرة</button>
<div id="pullmsg" class="hint"></div></section>

<section><h2>٢) اقتران الموبايل</h2>
<p>الكود ده هتكتبه في تطبيق الموبايل (أو صفحة الوكيل على الموبايل) بعد ما الوكيل يشتغل.
صالح ١٠ دقايق، ولو انتهى اعمل كود جديد من الكمبيوتر بـ <span dir="ltr">python -m agent pair</span>.</p>
<div class="code" id="paircode">------</div>
<button class="ghost" id="pair-btn">اعمل كود جديد</button>
<label><input type="checkbox" id="lan" class="auto-w">
اسمح للموبايل يوصل للوكيل على الشبكة المحلية (Wi-Fi البيت / Tailscale)</label>
<p class="hint">من غير العلامة دي الوكيل بيشتغل على الكمبيوتر ده بس. العلامة بتفتح HTTP غير مشفر على شبكة البيت (insecure_lan) — الأأمن Tailscale أو شهادة TLS. ما تفتحش المنفذ على الإنترنت مباشرة أبداً.</p>
<p class="hint"><b>الوصول من أي مكان (Tailscale):</b> المثبّت جهّز Tailscale على الكمبيوتر وفتحه لك — سجّل دخول بإيميلك، وثبّته على الموبايل وسجّل بنفس الإيميل، وبعدين من إعدادات الوكيل هتلاقي عنوان Tailscale (بيبدأ بـ100.) جاهزاً للنسخ؛ اكتبه في التطبيق مع كود الاقتران وهيشتغل من أي شبكة من غير فتح منافذ.</p>
</section>

<section><h2>٣) الإيميل (اختياري)</h2>
<label>الإيميل</label><input id="email" type="email" dir="ltr" placeholder="name@example.com">
<label>كلمة سر التطبيق (مش كلمة سر حسابك — من إعدادات أمان Google: App passwords)</label>
<input id="email_password" type="password" dir="ltr" autocomplete="off">
<label>خادم IMAP</label><input id="imap_host" dir="ltr" value="imap.gmail.com">
<label>خادم SMTP</label><input id="smtp_host" dir="ltr" value="smtp.gmail.com"></section>

<section><h2>٤) Telegram (اختياري)</h2>
<p class="hint">كلّم @BotFather وابعت /newbot عشان تاخد التوكن. رقم الشات: كلّم البوت
أي رسالة وبعدين افتح <span dir="ltr">api.telegram.org/bot&lt;TOKEN&gt;/getUpdates</span>
ودوّر على chat id. التفاصيل في docs/telegram-setup-ar.md</p>
<label>التوكن</label><input id="telegram_token" type="password" dir="ltr" autocomplete="off">
<label>رقم الشات بتاعك</label><input id="telegram_chat_id" dir="ltr" inputmode="numeric"></section>

<div id="msg"></div>
<button id="finish-btn">خلصت — شغّل وكيلي ✓</button>
<button class="ghost" id="skip-btn">تخطي الإعداد دلوقتي</button>
</main><script nonce="__CSP_NONCE__">
const T="__TOKEN__",H={"Content-Type":"application/json","X-Wizard-Token":T};
const $=id=>document.getElementById(id);
async function models(){try{const r=await(await fetch("/wizard/models")).json();
$("models").innerHTML=r.ollama_up?("Ollama شغال ✓ الموديلات الموجودة: "+
(r.models.join("، ")||"لا شيء بعد")+(r.recommended_present?
' <span class="ok">— الموصى به موجود ✓</span>':
' <span class="bad">— الموصى به لسه مش موجود، نزّله بالزرار تحت أو سيب المثبّت ينزّله.</span>')):
'<span class="bad">Ollama مش شغال أو مش مثبّت — ثبّته من ollama.com وبعدين حدّث الصفحة، أو كمّل الإعداد والمثبّت هيحاول تاني.</span>';
}catch(e){$("models").textContent="تعذر فحص Ollama."}}
async function pair(){const r=await(await fetch("/wizard/pair",{method:"POST",headers:H,body:"{}"})).json();
$("paircode").textContent=r.code||"------";}
async function pull(){for(const m of[$("model").value,"nomic-embed-text"]){
$("pullmsg").textContent="بينزّل "+m+" … ممكن ياخد دقايق حسب النت.";
const r=await(await fetch("/wizard/pull",{method:"POST",headers:H,
body:JSON.stringify({model:m})})).json();
if(!r.ok){$("pullmsg").textContent=r.message;return;}
while(true){await new Promise(s=>setTimeout(s,3000));
const s=await(await fetch("/wizard/pull-status")).json();
$("pullmsg").textContent=s.message;if(s.done)break;}}models();}
async function finish(skip){const body=skip?{model:$("model").value,lan_access:$("lan").checked}:{
model:$("model").value,lan_access:$("lan").checked,email:$("email").value.trim(),
email_password:$("email_password").value,imap_host:$("imap_host").value.trim(),
smtp_host:$("smtp_host").value.trim(),telegram_token:$("telegram_token").value.trim(),
telegram_chat_id:$("telegram_chat_id").value.trim()};
const r=await fetch("/wizard/finish",{method:"POST",headers:H,body:JSON.stringify(body)});
const d=await r.json();
if(!r.ok){$("msg").innerHTML='<span class="bad">'+(d.error||"حصلت مشكلة")+"</span>";return;}
document.body.innerHTML="<main><h1>تمام ✓ بيجهّز وكيلي…</h1>"+
"<p>الصفحة دي هتتحول لواجهة الوكيل لوحدها أول ما يشتغل. لو ما حصلش خلال دقيقة، "+
'افتح <a href="http://127.0.0.1:8765">127.0.0.1:8765</a> بنفسك.</p></main>';
const t=setInterval(async()=>{try{const h=await fetch("/api/health");
if(h.ok){clearInterval(t);location.href="/";}}catch(e){}},2000);}
$("pull-btn").addEventListener("click",pull);
$("pair-btn").addEventListener("click",pair);
$("finish-btn").addEventListener("click",()=>finish(false));
$("skip-btn").addEventListener("click",()=>finish(true));
models();pair();
</script></body></html>"""


def make_wizard_handler(root: Path, token: str, puller: Puller,
                        on_finish) -> type[BaseHTTPRequestHandler]:
    root = Path(root)

    class Handler(BaseHTTPRequestHandler):
        server_version = "WakilyWizard/1.0"
        sys_version = ""
        timeout = 30.0  # drop idle/slow connections

        def log_message(self, *args):  # secrets never enter logs
            pass

        def _local_host(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0].strip("[]")
            return host in ("127.0.0.1", "localhost", "::1")

        def _send(self, body: bytes, ctype: str, code: int = 200,
                  nonce: str | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            if nonce:
                self.send_header(
                    "Content-Security-Policy",
                    f"default-src 'self'; script-src 'nonce-{nonce}'; "
                    f"style-src 'nonce-{nonce}'; connect-src 'self'; "
                    "object-src 'none'; base-uri 'none'; "
                    "frame-ancestors 'none'; form-action 'self'")
            else:
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'none'; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _json(self, obj, code: int = 200):
            self._send(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8", code)

        def do_GET(self):
            if not self._local_host():
                return self._json({"error": "forbidden"}, 403)
            if self.path == "/":
                nonce = secrets.token_urlsafe(18)
                page = (_PAGE.replace("__TOKEN__", token)
                        .replace("__CSP_NONCE__", nonce))
                return self._send(page.encode("utf-8"),
                                  "text/html; charset=utf-8", nonce=nonce)
            if self.path == "/wizard/models":
                return self._json(check_models())
            if self.path == "/wizard/pull-status":
                return self._json(puller.state)
            if self.path == "/wizard/status":
                return self._json(configured_status(root))
            return self._json({"error": "not found"}, 404)

        def do_POST(self):
            if not self._local_host():
                return self._json({"error": "forbidden"}, 403)
            if not secrets.compare_digest(
                    self.headers.get("X-Wizard-Token", ""), token):
                return self._json({"error": "forbidden"}, 403)
            origin = self.headers.get("Origin", "")
            if origin and not re.match(
                    r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$",
                    origin):
                return self._json({"error": "forbidden"}, 403)
            ctype = (self.headers.get("Content-Type", "")
                     .split(";")[0].strip().lower())
            if ctype != "application/json":
                return self._json(
                    {"error": "لازم Content-Type: application/json"}, 415)
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0 or length > 65_536:
                return self._json({"error": "طلب غير صالح"}, 400)
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(data, dict):
                    raise ValueError
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                return self._json({"error": "JSON غير صالح"}, 400)
            if self.path == "/wizard/pair":
                from .auth import Auth
                (root / "data").mkdir(parents=True, exist_ok=True)
                auth = Auth(root / "data" / "auth.db")
                try:
                    # Local first-run wizard: the owner's own device.
                    code = auth.new_pairing_code(role="owner")
                finally:
                    auth.close()
                return self._json({"code": code, "ttl_seconds": 600})
            if self.path == "/wizard/pull":
                return self._json(puller.start(str(data.get("model", ""))))
            if self.path == "/wizard/finish":
                try:
                    summary = apply_wizard(root, data)
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
                self._json(summary)
                threading.Thread(target=on_finish, daemon=True).start()
                return
            return self._json({"error": "not found"}, 404)

    return Handler


def run_wizard(root: Path, port: int = 8765, open_browser: bool = True) -> int:
    """Serve the wizard until finished/skipped or Enter pressed in console."""
    root = Path(root)
    token = secrets.token_urlsafe(24)
    finished = threading.Event()
    server = ThreadingHTTPServer(
        ("127.0.0.1", port),
        make_wizard_handler(root, token, Puller(), finished.set))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}/"
    print(f"معالج أول تشغيل شغال على {url}")
    print("كمّل الإعداد في المتصفح، أو اضغط Enter هنا للتخطي.")
    if open_browser:
        webbrowser.open(url)
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            # Console Enter = skip; wizard finish sets the event first.
            waiter = threading.Thread(
                target=lambda: (input(), finished.set()), daemon=True)
            waiter.start()
        finished.wait()
    except KeyboardInterrupt:
        print("اتلغى الإعداد — تقدر تعيده بـ: python -m agent.wizard --force")
        server.shutdown()
        server.server_close()
        return 130
    server.shutdown()
    server.server_close()
    if needs_wizard(root):
        # Skipped via console Enter: record it so installs don't nag, but
        # keep defaults (recommended model) written for a working agent.
        apply_wizard(root, {})
        print("اتخطى الإعداد — الإعدادات الافتراضية اتكتبت. "
              "تعيده أي وقت بـ: python -m agent.wizard --force")
    else:
        print("الإعداد خلص ✓")
    return 0


def run_cli(root: Path) -> int:
    """Terminal fallback if no browser is available. Same apply logic."""
    print("إعداد وكيلي — Enter لتخطي أي خطوة اختيارية.")
    print(f"الموديل الموصى به لجهازك: {RECOMMENDED_MODEL} (+ {EMBED_MODEL} للذاكرة)")
    model = input(f"الموديل [{RECOMMENDED_MODEL}]: ").strip() or RECOMMENDED_MODEL
    lan = input("اسمح للموبايل على الشبكة المحلية؟ [y/N]: ").strip().lower() == "y"
    email = input("الإيميل (اختياري): ").strip()
    email_pw = ""
    if email:
        import getpass
        email_pw = getpass.getpass("كلمة سر التطبيق: ")
    token = input("توكن Telegram (اختياري): ").strip()
    chat_id = input("رقم شات Telegram: ").strip() if token else ""
    try:
        summary = apply_wizard(root, {
            "model": model, "lan_access": lan, "email": email,
            "email_password": email_pw, "telegram_token": token,
            "telegram_chat_id": chat_id})
    except ValueError as exc:
        print("خطأ:", exc)
        return 2
    from .auth import Auth
    (Path(root) / "data").mkdir(parents=True, exist_ok=True)
    auth = Auth(Path(root) / "data" / "auth.db")
    try:
        # Local CLI wizard: the owner's own device.
        print(f"كود اقتران الموبايل (١٠ دقايق): {auth.new_pairing_code(role='owner')}")
    finally:
        auth.close()
    print("خلص الإعداد ✓", summary)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="معالج أول تشغيل لوكيلي")
    parser.add_argument("--force", action="store_true",
                        help="شغّل المعالج حتى لو الإعداد خلص قبل كده")
    parser.add_argument("--cli", action="store_true", help="إعداد من الطرفية")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--root", default=".", help="مجلد المشروع")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not args.force and not needs_wizard(root):
        print("الإعداد خلص قبل كده — استخدم --force لإعادته.")
        return 0
    if args.cli:
        return run_cli(root)
    return run_wizard(root, port=args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
