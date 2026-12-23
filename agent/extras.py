"""v0.5 beyond-Claude layer: encrypted backup, audit export, deep doctor,
specialist subagents. Stdlib only.

Encrypted backup format: magic | salt(16) | nonce(12) | HMAC-SHA256(32) |
ChaCha20 ciphertext. Key = scrypt(passphrase, salt). Encrypt-then-MAC.
Passphrase comes from env AGENT_BACKUP_PASSPHRASE only — never a tool
argument, so it can never land in the action ledger.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import shutil
import struct
import time
from pathlib import Path

from .redact import redact, redact_obj

MAGIC = b"AMRAGENT-ENC1\n"


class ExtrasError(RuntimeError):
    pass


# ---------- ChaCha20 (RFC 8439) ----------
def _rotl(v: int, c: int) -> int:
    return ((v << c) | (v >> (32 - c))) & 0xFFFFFFFF


def _quarter(x: list[int], a: int, b: int, c: int, d: int) -> None:
    x[a] = (x[a] + x[b]) & 0xFFFFFFFF; x[d] = _rotl(x[d] ^ x[a], 16)
    x[c] = (x[c] + x[d]) & 0xFFFFFFFF; x[b] = _rotl(x[b] ^ x[c], 12)
    x[a] = (x[a] + x[b]) & 0xFFFFFFFF; x[d] = _rotl(x[d] ^ x[a], 8)
    x[c] = (x[c] + x[d]) & 0xFFFFFFFF; x[b] = _rotl(x[b] ^ x[c], 7)


def chacha20(key: bytes, nonce: bytes, data: bytes) -> bytes:
    consts = [0x61707865, 0x3320646E, 0x79622D32, 0x6B206574]
    key_words = list(struct.unpack("<8I", key))
    nonce_words = list(struct.unpack("<3I", nonce))
    out = bytearray()
    counter = 0
    for offset in range(0, len(data), 64):
        state = consts + key_words + [counter] + nonce_words
        work = list(state)
        for _ in range(10):
            _quarter(work, 0, 4, 8, 12); _quarter(work, 1, 5, 9, 13)
            _quarter(work, 2, 6, 10, 14); _quarter(work, 3, 7, 11, 15)
            _quarter(work, 0, 5, 10, 15); _quarter(work, 1, 6, 11, 12)
            _quarter(work, 2, 7, 8, 13); _quarter(work, 3, 4, 9, 14)
        block = struct.pack("<16I", *[((work[i] + state[i]) & 0xFFFFFFFF)
                                      for i in range(16)])
        chunk = data[offset:offset + 64]
        out += bytes(a ^ b for a, b in zip(chunk, block))
        counter += 1
    return bytes(out)


def _derive(passphrase: str, salt: bytes) -> tuple[bytes, bytes]:
    material = hashlib.scrypt(passphrase.encode("utf-8"), salt=salt,
                              n=2 ** 15, r=8, p=1, dklen=64, maxmem=128 * 1024 * 1024)
    return material[:32], material[32:]


def encrypt_bytes(plain: bytes, passphrase: str) -> bytes:
    salt, nonce = os.urandom(16), os.urandom(12)
    enc_key, mac_key = _derive(passphrase, salt)
    cipher = chacha20(enc_key, nonce, plain)
    tag = hmac.new(mac_key, MAGIC + salt + nonce + cipher, hashlib.sha256).digest()
    return MAGIC + salt + nonce + tag + cipher


def decrypt_bytes(blob: bytes, passphrase: str) -> bytes:
    head = len(MAGIC) + 16 + 12 + 32
    if len(blob) < head or not blob.startswith(MAGIC):
        raise ExtrasError("ملف مش نسخة مشفرة صالحة.")
    salt = blob[len(MAGIC):len(MAGIC) + 16]
    nonce = blob[len(MAGIC) + 16:len(MAGIC) + 28]
    tag = blob[len(MAGIC) + 28:head]
    cipher = blob[head:]
    enc_key, mac_key = _derive(passphrase, salt)
    expected = hmac.new(mac_key, MAGIC + salt + nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ExtrasError("كلمة السر غلط أو الملف متعدّل — رفض فك التشفير.")
    return chacha20(enc_key, nonce, cipher)


def _passphrase() -> str:
    pw = os.environ.get("AGENT_BACKUP_PASSPHRASE", "")
    if len(pw) < 10:
        raise ExtrasError(
            "اضبط AGENT_BACKUP_PASSPHRASE في البيئة (10 حروف على الأقل) — "
            "كلمة السر لا تمر كوسيط أداة أبداً عشان ما تتسجلش.")
    return pw


def backup_encrypted(cfg, out: Path) -> str:
    """Encrypted backup, written atomically; the plaintext archive only
    ever exists as a short-lived temp file beside the output."""
    import tempfile
    from . import complete as C
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, plain_name = tempfile.mkstemp(prefix=".agent-plain-",
                                      suffix=".zip", dir=str(out.parent))
    os.close(fd)
    plain_zip = Path(plain_name)
    tmp_out = None
    try:
        C.backup(cfg, plain_zip)
        if plain_zip.stat().st_size > C.MAX_BACKUP_ARCHIVE_BYTES:
            raise ExtrasError("النسخة أكبر من الحد المسموح للتشفير.")
        blob = encrypt_bytes(plain_zip.read_bytes(), _passphrase())
        fd, tmp_name = tempfile.mkstemp(prefix=".agent-enc-",
                                        dir=str(out.parent))
        tmp_out = Path(tmp_name)
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        os.replace(tmp_out, out)
        tmp_out = None
    finally:
        plain_zip.unlink(missing_ok=True)
        if tmp_out is not None:
            tmp_out.unlink(missing_ok=True)
    return f"نسخة مشفرة: {out.name} ({out.stat().st_size} بايت، ChaCha20+HMAC+scrypt)"


def restore_encrypted(cfg, archive: Path) -> str:
    """Decrypt, then *stage* the restore (never touches live DBs, §5.4).
    The plaintext temp file lives outside the data dir and is removed."""
    import tempfile
    from . import complete as C
    archive = Path(archive)
    if not archive.is_file() or \
            archive.stat().st_size > C.MAX_BACKUP_ARCHIVE_BYTES + 1024:
        raise ExtrasError("ملف النسخة المشفرة غير موجود أو أكبر من الحد.")
    plain = decrypt_bytes(archive.read_bytes(), _passphrase())
    parent = Path(cfg.data_dir).parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wakili-restore-",
                                    suffix=".zip", dir=str(parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(plain)
        return C.restore(cfg, tmp)
    finally:
        tmp.unlink(missing_ok=True)


# ---------- Audit export ----------
def audit_export(agent, out: Path) -> str:
    data = {
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "version": "0.5",
        "actions": agent.actions.trace(limit=5000),
        "pending_approvals": agent.actions.pending_approvals(),
        "provider_stats": agent.router.stats_snapshot()
        if hasattr(agent.router, "stats_snapshot") else {},
        "facts_count": len(agent.memory.all_facts()),
        "contradictions_open": len(agent.memory.contradictions()),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(redact_obj(data), ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, out)
    return f"سجل تدقيق مصدّر (منقّح من الأسرار): {out.name} — {len(data['actions'])} إجراء"


# ---------- Deep doctor ----------
def doctor_deep(agent) -> dict:
    cfg = agent.cfg
    checks: dict = {"version": "0.5", "python": platform.python_version(),
                    "os": f"{platform.system()} {platform.release()}"}
    for name, db in (("memory", agent.memory.db), ("actions", agent.actions.db),
                     ("calendar", agent.calendar.db), ("auth", agent.auth.db)):
        try:
            row = db.execute("PRAGMA integrity_check").fetchone()
            checks[f"db_{name}"] = "ok" if row and row[0] == "ok" else str(row)
        except Exception as exc:
            checks[f"db_{name}"] = redact(str(exc))
    try:
        usage = shutil.disk_usage(str(Path(cfg.data_dir).parent or "."))
        checks["disk_free_gb"] = round(usage.free / 1e9, 1)
    except Exception:
        checks["disk_free_gb"] = "unknown"
    for d in cfg.workspace_dirs:
        checks[f"workspace_writable:{d}"] = os.access(d, os.W_OK)
    # secrets must not sit in config.toml
    cfg_file = Path(getattr(cfg, "config_path", "config.toml"))
    if cfg_file.exists():
        text = cfg_file.read_text(encoding="utf-8", errors="ignore")
        checks["config_has_literal_secret"] = any(
            marker in text for marker in ("sk-", "api_key =", "api_key="))
    checks["providers"] = [{"name": p.name, "kind": getattr(p, "kind", "openai"),
                            "model": p.model,
                            "key_env_set": bool(cfg.provider_key(p))}
                           for p in cfg.providers]
    checks["provider_stats"] = agent.router.stats_snapshot() \
        if hasattr(agent.router, "stats_snapshot") else {}
    checks["embedding"] = {"model": getattr(cfg, "embedding_model", ""),
                           "embedder": getattr(agent.memory.embedder, "name", ""),
                           "verified": bool(getattr(
                               agent.memory.embedder, "verified", False)),
                           "fallback_active": bool(
                               getattr(agent.memory.embedder, "last_fallback", False))}
    checks["tools_count"] = len(agent.tools.registry)
    checks["skills"] = [s.name for s in getattr(agent, "skills", [])]
    checks["jobs"] = len(agent.jobs.list()) if hasattr(agent, "jobs") else 0
    checks["telegram"] = agent.telegram.status() if hasattr(agent, "telegram") else {}
    checks["contradictions_open"] = len(agent.memory.contradictions())
    checks["code_execution"] = bool(cfg.allow_code_execution)
    checks["private_network"] = bool(cfg.allow_private_network_access)
    return checks


# ---------- Specialist subagents ----------
PROFILES = {
    "researcher": {
        "desc": "باحث: ويب وذاكرة ومستندات",
        # كل أدواته LOW/MEDIUM، فـ assist كفاية.
        "min_level": "assist",
        "tools": {"web_search", "web_fetch", "deep_research", "recall",
                  "read_file", "search_files", "doc_read", "list_files"}},
    "coder": {
        "desc": "مبرمج: ملفات وكود بموافقة",
        # write_file MEDIUM ⇒ assist. (shell حرج، وبيحتاج full + موافقة،
        # فمش بيحدد الحد الأدنى للبروفايل.)
        "min_level": "assist",
        "tools": {"read_file", "write_file", "search_files", "list_files",
                  "shell", "run_python", "restricted_python", "sandbox_run",
                  "recall"}},
    "organizer": {
        "desc": "منظّم: مهام وتقويم وتذكيرات وملفات",
        # move_file HIGH ⇒ balanced، والمهمة بتتولّد عليه وبتقول السبب.
        "min_level": "balanced",
        "tools": {"add_task", "list_tasks", "complete_task", "add_reminder",
                  "due_reminders", "calendar_add", "calendar_upcoming",
                  "organize_plan", "list_files", "move_file", "recall",
                  "remember"}},
    "comms": {
        "desc": "تواصل: بريد وتقويم (الإرسال بموافقة عمرو)",
        # send_email HIGH ⇒ balanced.
        "min_level": "balanced",
        "tools": {"email_search", "email_read", "send_email",
                  "calendar_upcoming", "recall"}},
}


def run_subagent(agent, profile: str, task: str, allowed_tools=None) -> dict:
    spec = PROFILES.get(profile)
    if spec is None:
        raise ExtrasError(f"ملف وكيل فرعي غير معروف: {profile}. "
                          f"المتاح: {', '.join(PROFILES)}")
    allowed = spec["tools"] & set(agent.tools.registry)
    # سقف إضافي من برّه (مستوى الاستقلال): تقاطع بس، عمره ما بيوسّع.
    if allowed_tools is not None:
        allowed = allowed & set(allowed_tools)
    out = agent.chat(task, allowed_tools=allowed,
                     system_extra=f"أنت وكيل فرعي متخصص ({spec['desc']}). "
                                  "نفّذ المهمة بأدواتك بس وارجع بنتيجة مركزة.",
                     # خطوة قراءة نتيجتها هي الإجابة: لفة موديل زيادة بتعيد
                     # صياغة نفس الكلام. الحكم على الخطوة من السجل، مش منه.
                     finish_on_tool_result=True)
    return {"profile": profile, "reply": out.get("reply", ""),
            "trace": out.get("trace", []),
            "pending_approval": out.get("pending_approval")}
