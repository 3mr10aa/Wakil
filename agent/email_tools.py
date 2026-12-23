"""Phase 2 — email via stdlib IMAP (read/search) + SMTP (send, approval-gated).

Config from environment only: AGENT_EMAIL, AGENT_EMAIL_PASSWORD (app password),
AGENT_IMAP_HOST, AGENT_SMTP_HOST, ports optional. No secrets in code/files.
"""
from __future__ import annotations

import email
import imaplib
import os
import smtplib
from email.header import decode_header
from email.message import EmailMessage


class EmailUnavailable(RuntimeError):
    pass


def _cfg() -> dict:
    cfg = {
        "user": os.environ.get("AGENT_EMAIL", ""),
        "password": os.environ.get("AGENT_EMAIL_PASSWORD", ""),
        "imap_host": os.environ.get("AGENT_IMAP_HOST", "imap.gmail.com"),
        "imap_port": int(os.environ.get("AGENT_IMAP_PORT", "993")),
        "smtp_host": os.environ.get("AGENT_SMTP_HOST", "smtp.gmail.com"),
        "smtp_port": int(os.environ.get("AGENT_SMTP_PORT", "587")),
    }
    if not cfg["user"] or not cfg["password"]:
        raise EmailUnavailable(
            "الإيميل مش مهيأ: حط AGENT_EMAIL وAGENT_EMAIL_PASSWORD (كلمة سر تطبيق) "
            "في متغيرات البيئة — شوف .env.example. مش هنمثل إنه شغال.")
    return cfg


def _decode(value: str) -> str:
    parts = decode_header(value or "")
    return "".join(
        (b.decode(enc or "utf-8", "ignore") if isinstance(b, bytes) else b)
        for b, enc in parts)


class EmailTools:
    def __init__(self, imap_factory=None, smtp_factory=None):
        self._imap_factory = imap_factory
        self._smtp_factory = smtp_factory

    def _imap(self, cfg):
        if self._imap_factory:
            return self._imap_factory(cfg)
        box = imaplib.IMAP4_SSL(cfg["imap_host"], cfg["imap_port"])
        box.login(cfg["user"], cfg["password"])
        return box

    def search(self, query: str = "", limit: int = 10) -> str:
        cfg = _cfg()
        box = self._imap(cfg)
        try:
            box.select("INBOX", readonly=True)
            criteria = f'(TEXT "{query}")' if query else "ALL"
            _, data = box.search(None, criteria)
            ids = data[0].split()[-limit:]
            lines = []
            for mid in reversed(ids):
                _, raw = box.fetch(mid, "(RFC822.HEADER)")
                msg = email.message_from_bytes(raw[0][1])
                lines.append(f"- [{mid.decode()}] {_decode(msg.get('Subject',''))} "
                             f"من {_decode(msg.get('From',''))} — {msg.get('Date','')}")
            return "\n".join(lines) or "لا رسائل مطابقة"
        finally:
            try:
                box.logout()
            except Exception:
                pass

    def read(self, message_id: str) -> str:
        cfg = _cfg()
        box = self._imap(cfg)
        try:
            box.select("INBOX", readonly=True)
            _, raw = box.fetch(str(message_id).encode(), "(RFC822)")
            msg = email.message_from_bytes(raw[0][1])
            body = ""
            if msg.is_multipart():
                for part in msg.walk():
                    if part.get_content_type() == "text/plain":
                        body = part.get_payload(decode=True).decode(
                            part.get_content_charset() or "utf-8", "ignore")
                        break
            else:
                body = msg.get_payload(decode=True).decode(
                    msg.get_content_charset() or "utf-8", "ignore")
            return (f"الموضوع: {_decode(msg.get('Subject',''))}\n"
                    f"من: {_decode(msg.get('From',''))}\n\n{body[:8000]}")
        finally:
            try:
                box.logout()
            except Exception:
                pass

    def send(self, to: str, subject: str, body: str) -> str:
        """Sensitive: only reached after approval gate."""
        cfg = _cfg()
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = cfg["user"], to, subject
        msg.set_content(body)
        if self._smtp_factory:
            server = self._smtp_factory(cfg)
        else:
            server = smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"], timeout=30)
            server.starttls()
            server.login(cfg["user"], cfg["password"])
        try:
            server.send_message(msg)
        finally:
            try:
                server.quit()
            except Exception:
                pass
        return f"اتبعت إيميل إلى {to}: {subject}"
