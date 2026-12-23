"""Config: config.toml + environment overrides. No secrets in code."""
from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


_WINDOWS_ABS = re.compile(r"^[A-Za-z]:[\\/]")


def is_absolute_path(value: str | Path) -> bool:
    """Windows drive paths count as absolute even when the tests run on Linux.

    ``Path("D:/Wakil/models").is_absolute()`` is False on POSIX, and a config
    written on Windows must not be silently re-rooted under the app folder.
    """
    text = str(value)
    return Path(text).is_absolute() or bool(_WINDOWS_ABS.match(text))


def load_env_file(path: str | Path = ".env") -> None:
    """Load simple KEY=VALUE entries without overriding process environment."""
    env_path = Path(path)
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key.replace("_", "").isalnum() or not key or key[0].isdigit():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, value)


@dataclass
class ProviderCfg:
    name: str
    base_url: str
    model: str
    api_key_env: str = ""          # name of env var holding the key, never the key itself
    kind: str = "openai"           # openai | anthropic | ollama (native APIs)
    timeout: float = 120.0
    cost_per_1k_chars: float = 0.0  # for the learning router; 0 = local/free
    num_ctx: int = 0               # Ollama native context window (0 = cfg budget)


@dataclass
class Config:
    data_dir: Path = Path("data")
    workspace_dirs: list[Path] = field(default_factory=lambda: [Path("workspace")])
    shell_allowlist: list[str] = field(
        default_factory=lambda: ["echo", "dir", "ls", "pwd", "whoami", "date", "git"])
    providers: list[ProviderCfg] = field(default_factory=list)
    routes: dict[str, str] = field(default_factory=dict)  # task -> provider name
    host: str = "127.0.0.1"
    port: int = 8765
    max_steps: int = 8
    language: str = "ar"
    browser_headless: bool = False
    briefing_hour: int = 8
    # Dev-only escape hatch: when True, any loopback process is treated as
    # the owner without pairing. Default False (review §4.3) — the local
    # owner signs in through pairing/session like every other device.
    allow_localhost: bool = False
    allow_code_execution: bool = False
    code_sandbox: str = "none"  # none | docker (merged v1.0.2)
    docker_image: str = "python:3.12-slim"
    context_budget_tokens: int = 12000
    allow_private_network_access: bool = False
    max_request_bytes: int = 1_048_576
    # v1.0.7: one uploaded attachment (the phone's plus control). The JSON
    # request limit stays small; this one bounds the raw upload body only.
    max_attachment_bytes: int = 25 * 1024 * 1024
    # DNS names allowed in the Host header (e.g. a Tailscale MagicDNS name
    # or a reverse-proxy hostname). Loopback names and IP literals are
    # always allowed; any other DNS name is rejected (DNS-rebinding guard).
    allowed_hosts: list[str] = field(default_factory=list)
    # Optional direct TLS: paths to a PEM certificate + private key. When
    # set, the server speaks HTTPS and session cookies get the Secure flag.
    # Alternative: terminate TLS at a reverse proxy / Tailscale and set
    # tls_proxy=True ONLY if that proxy strips client-supplied
    # X-Forwarded-* headers (see config.toml comments).
    tls_cert_file: str = ""
    tls_key_file: str = ""
    tls_proxy: bool = False
    # Explicit acknowledgment for serving plain HTTP on a non-loopback
    # interface (review §4.4). Without TLS or this flag the server refuses
    # to bind beyond loopback.
    insecure_lan: bool = False
    # v1.0.8: درجة المحتوى الافتراضية لسُلَّم الطرق. private = لا يغادر الجهاز،
    # no_train = يجوز لمزود لا يدرّب، public = يجوز لأي مزود.
    content_grade: str = "no_train"
    # P0: تحقق المخطط — كل قيمة مش معروفة أو مفتاح غريب بيتسجل هنا بدل ما
    # يتبلع في صمت. السلوك الآمن ما اتغيّرش، بس بقى ظاهر.
    config_warnings: list[str] = field(default_factory=list)
    # عناوين مضيفنا على الإنترنت (R3). أي مزود عنوانه هنا يُصنَّف R3 لا R4.
    our_hosts: list[str] = field(default_factory=list)
    session_ttl_hours: float = 12.0
    rate_limit_per_minute: int = 240
    connection_timeout_seconds: float = 30.0
    piper_path: str = ""
    piper_model: str = ""
    embedding_model: str = "nomic-embed-text"
    embedding_base_url: str = "http://localhost:11434"
    # Where the models live. Empty = <app>\engine\models. Set by the installer
    # from the drive Amr picked, and changeable later (agent/model_store.py).
    models_dir: str = ""
    # Path to an engine already installed on this machine (Ollama from earlier
    # work). Empty = the one inside the app folder.
    engine_path: str = ""
    # Path to the engine pack he already has, so we never re-download it.
    engine_pack_path: str = ""
    # Update feed: configuration only, never a guess in code.
    update_repo: str = ""
    update_feed_url: str = ""
    update_asset: str = "Wakil.exe"
    update_enabled: bool = True
    skills_dir: str = "skills"
    telegram_enabled: bool = False
    # v1.0.3 policy modes: default | plan (no mutations) | accept_edits
    # (file edits auto-approved; sensitive actions still need approval).
    # تعديل البرنامج لكوده هو: مقفول افتراضيًا، وبيتفتح بطلب صريح.
    selfdev_code_edit: bool = False
    # مين ينفّذ الأدوات لما الوكيل المحلي مش موجود (قرار أمرو ٢٢ ديسمبر ٢٠٢٦):
    # auto = اللي متاح، local = المحلي بس، hosted = المستضاف بس.
    tool_exec: str = "auto"
    # فحص الموديل جوّه التطبيق (ردّ؟ نادى أداة؟): مقفول افتراضياً، وبيتفتح
    # بقرار صريح من صاحب الجهاز. مفيش تشغيل تلقائي.
    model_probe_enabled: bool = False
    # الموديل الافتراضي: التطبيق ينزّله بنفسه لو مش موجود (قرار أمرو).
    auto_model_download: bool = True
    policy_mode: str = "default"
    approval_mode: str = "ask_above_low"  # ask_above_low | strict (المالك فقط)
    # اختيار الموديل بيدّي على اختيار الجهاز التلقائي؛ فاضي = حسب الرام.
    gguf_model: str = ""
    policy_allow: list[str] = field(default_factory=list)  # fnmatch tool rules
    policy_deny: list[str] = field(default_factory=list)
    config_path: str = "config.toml"

    @staticmethod
    def package_root() -> Path:
        """مجلد الحزمة نفسه — مرجع المسارات النسبية.

        المسار النسبي بيتحلّ من مجلد التشغيل، وعلى ويندوز الاختصار ممكن يفتح
        بمجلد تاني، فبيتعمل مجلد بيانات فاضي في المكان الغلط.

        وفي نسخة EXE واحدة (PyInstaller onefile) `__file__` بيشاور على نسخة
        مؤقتة بتتمسح بعد الإغلاق — فالبيانات كانت هتضيع مع كل تشغيل. مرجع
        المسارات ساعتها هو مجلد الـEXE نفسه.
        """
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        return Path(__file__).resolve().parents[1]

    def resolve_paths(self) -> "Config":
        root = self.package_root()
        if not Path(self.data_dir).is_absolute():
            self.data_dir = root / self.data_dir
        self.workspace_dirs = [p if Path(p).is_absolute() else root / p
                               for p in self.workspace_dirs]
        if self.skills_dir and not Path(self.skills_dir).is_absolute():
            self.skills_dir = str(root / self.skills_dir)
        if self.models_dir and not is_absolute_path(self.models_dir):
            self.models_dir = str(root / self.models_dir)
        if self.config_path and not Path(self.config_path).is_absolute():
            self.config_path = str(root / self.config_path)
        return self

    @staticmethod
    def load(path: str | Path = "config.toml") -> "Config":
        load_env_file()
        cfg = Config()
        p = Path(path)
        if p.exists():
            raw = tomllib.loads(p.read_text(encoding="utf-8"))
            for pr in raw.get("providers", []):
                if pr.get("api_key"):
                    raise ValueError(
                        "ممنوع كتابة api_key في config.toml — حط المفتاح في متغير بيئة "
                        "واذكر اسمه في api_key_env بس.")
            a = raw.get("agent", {})
            cfg.data_dir = Path(a.get("data_dir", cfg.data_dir))
            cfg.workspace_dirs = [Path(x) for x in a.get("workspace_dirs", ["workspace"])]
            cfg.shell_allowlist = list(a.get("shell_allowlist", cfg.shell_allowlist))
            cfg.host = a.get("host", cfg.host)
            cfg.port = int(a.get("port", cfg.port))
            cfg.max_steps = int(a.get("max_steps", cfg.max_steps))
            cfg.language = a.get("language", cfg.language)
            cfg.browser_headless = bool(a.get("browser_headless", cfg.browser_headless))
            cfg.briefing_hour = int(a.get("briefing_hour", cfg.briefing_hour))
            cfg.allow_localhost = bool(a.get("allow_localhost", cfg.allow_localhost))
            cfg.allow_code_execution = bool(a.get("allow_code_execution", cfg.allow_code_execution))
            _sb = str(a.get("code_sandbox", "none")).lower()
            cfg.code_sandbox = _sb if _sb in {"none", "docker"} else "none"
            cfg.docker_image = str(a.get("docker_image", cfg.docker_image)).strip() or cfg.docker_image
            cfg.context_budget_tokens = max(1000, min(int(a.get("context_budget_tokens", cfg.context_budget_tokens)), 200000))
            cfg.allow_private_network_access = bool(a.get("allow_private_network_access", cfg.allow_private_network_access))
            cfg.max_request_bytes = max(1024, min(int(a.get("max_request_bytes", cfg.max_request_bytes)), 8_388_608))
            cfg.max_attachment_bytes = max(
                1024, min(int(a.get("max_attachment_bytes",
                                    cfg.max_attachment_bytes)), 200 * 1024 * 1024))
            cfg.allowed_hosts = [str(h).strip().lower().rstrip(".")
                                 for h in a.get("allowed_hosts", [])
                                 if str(h).strip()]
            cfg.tls_cert_file = str(a.get("tls_cert_file", "")).strip()
            cfg.tls_key_file = str(a.get("tls_key_file", "")).strip()
            cfg.tls_proxy = bool(a.get("tls_proxy", False))
            cfg.insecure_lan = bool(a.get("insecure_lan", False))
            grade = str(a.get("content_grade", cfg.content_grade) or cfg.content_grade)
            if grade in ("private", "no_train", "public"):
                cfg.content_grade = grade
            else:
                cfg.config_warnings.append(
                    f"content_grade غير معروف: {grade!r} — استخدمنا {cfg.content_grade!r}")
            cfg.our_hosts = [str(x).strip().lower()
                             for x in a.get("our_hosts", cfg.our_hosts) if str(x).strip()]
            cfg.session_ttl_hours = max(
                0.25, min(float(a.get("session_ttl_hours",
                                      cfg.session_ttl_hours)), 168.0))
            cfg.rate_limit_per_minute = max(
                10, min(int(a.get("rate_limit_per_minute",
                                  cfg.rate_limit_per_minute)), 100_000))
            cfg.connection_timeout_seconds = max(
                1.0, min(float(a.get("connection_timeout_seconds",
                                     cfg.connection_timeout_seconds)), 600.0))
            cfg.piper_path = str(a.get("piper_path", ""))
            cfg.piper_model = str(a.get("piper_model", ""))
            cfg.embedding_model = str(a.get("embedding_model", cfg.embedding_model))
            cfg.embedding_base_url = str(a.get("embedding_base_url", cfg.embedding_base_url))
            cfg.models_dir = str(a.get("models_dir", cfg.models_dir) or "").strip()
            cfg.engine_path = str(a.get("engine_path", cfg.engine_path) or "").strip()
            cfg.engine_pack_path = str(a.get("engine_pack_path", cfg.engine_pack_path) or "").strip()
            upd = raw.get("update", {}) or {}
            cfg.update_repo = str(upd.get("repo", cfg.update_repo) or "").strip()
            cfg.update_feed_url = str(upd.get("feed_url", cfg.update_feed_url) or "").strip()
            cfg.update_asset = str(upd.get("asset", cfg.update_asset) or "Wakil.exe").strip()
            cfg.update_enabled = bool(upd.get("enabled", cfg.update_enabled))
            known = {f.name for f in __import__("dataclasses").fields(cfg)}
            for key in sorted(set(a) - known):
                cfg.config_warnings.append(f"مفتاح غير معروف في [agent]: {key}")
            cfg.skills_dir = str(a.get("skills_dir", cfg.skills_dir))
            cfg.telegram_enabled = bool(a.get("telegram_enabled", False))
            _pm = str(a.get("policy_mode", "default")).lower()
            cfg.policy_mode = _pm if _pm in {"default", "plan", "accept_edits"} else "default"
            _am = str(a.get("approval_mode", "ask_above_low")).lower()
            cfg.approval_mode = _am if _am in {"ask_above_low", "strict"} else "ask_above_low"
            cfg.selfdev_code_edit = bool(a.get("selfdev_code_edit",
                                               cfg.selfdev_code_edit))
            cfg.model_probe_enabled = bool(a.get("model_probe_enabled",
                                                 cfg.model_probe_enabled))
            cfg.auto_model_download = bool(a.get("auto_model_download",
                                                 cfg.auto_model_download))
            _te = str(a.get("tool_exec", cfg.tool_exec) or "auto").lower()
            cfg.tool_exec = _te if _te in {"auto", "local", "hosted"} else "auto"
            cfg.policy_allow = [str(x) for x in a.get("policy_allow", [])][:100]
            cfg.policy_deny = [str(x) for x in a.get("policy_deny", [])][:100]
            cfg.config_path = str(p)
            for pr in raw.get("providers", []):
                cfg.providers.append(ProviderCfg(
                    name=pr["name"], base_url=pr["base_url"].rstrip("/"),
                    model=pr["model"], api_key_env=pr.get("api_key_env", ""),
                    kind=pr.get("kind", "openai"), timeout=float(pr.get("timeout", 120)),
                    cost_per_1k_chars=float(pr.get("cost_per_1k_chars", 0.0)),
                    num_ctx=int(pr.get("num_ctx", 0))))
            cfg.routes = dict(raw.get("routes", {}))
        if not cfg.providers:
            cfg.providers = [ProviderCfg(
                name="ollama", base_url="http://localhost:11434/v1",
                # الموديل الافتراضي بعد قرار أمرو (٢٢ ديسمبر): النسخة المفتوحة
                # المتحقَّق منها. أي تغيير هنا لازم يطابق DEFAULT_MODEL في
                # agent/models_catalog.py، وفي تست بيثبت المطابقة.
                model="huihui_ai/qwen2.5-abliterate:7b", kind="ollama",
                num_ctx=16384)]
        # Environment overrides (keys come only from env, never from files in repo)
        if os.environ.get("AGENT_PORT"):
            cfg.port = int(os.environ["AGENT_PORT"])
        if os.environ.get("AGENT_DATA_DIR"):
            cfg.data_dir = Path(os.environ["AGENT_DATA_DIR"])
        if os.environ.get("AGENT_HOST"):
            cfg.host = os.environ["AGENT_HOST"]
        if os.environ.get("AGENT_INSECURE_LAN") == "1":
            cfg.insecure_lan = True
        # المسارات بتتحلّ الأول، وبعدين بتتعمل: الإنشاء قبل الحلّ كان بيعمل
        # مجلدات في مجلد التشغيل ويسب الحقيقي ناقص.
        cfg.resolve_paths()
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        for d in cfg.workspace_dirs:
            d.mkdir(parents=True, exist_ok=True)
        return cfg

    def provider_key(self, pr: ProviderCfg) -> str:
        """مفتاح المزود: المخزن المشفّر الأول، ومتغيّر البيئة احتياطي.

        المفاتيح بقت على الجهاز (قرار أمرو ٢٢ ديسمبر ٢٠٢٦)، فالمخزن هو
        المصدر. متغيّر البيئة فضل عشان التشغيل من غير واجهة ما يتكسرش.
        """
        try:
            from .keystore import key_for
            stored = key_for(self.package_root(), pr.name)
            if stored:
                return stored
        except Exception:                       # noqa: BLE001 - البيئة تفضل شغالة
            pass
        return os.environ.get(pr.api_key_env, "") if pr.api_key_env else ""
