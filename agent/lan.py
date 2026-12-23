"""LAN (phone pairing) settings — v1.0.5.

Real-device gap: the Settings page had no LAN toggle, so the server
stayed on loopback and the Android app could never reach it. This module
is the pure logic behind the new Settings section:

- detect this machine's LAN IPv4 (the exact address to type in the phone)
- read/write the persisted ``host`` + ``insecure_lan`` pair in config.toml
  (same writer the first-run wizard uses, so both paths agree)

Security posture is unchanged: loopback by default; binding beyond it
over plain HTTP still requires the owner's explicit confirmation, which
the API layer enforces before calling :func:`apply_lan_setting`.
"""
from __future__ import annotations

import ipaddress
import os
import socket
import subprocess
import tomllib
from pathlib import Path

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def is_loopback(host: str) -> bool:
    return (host or "").strip().lower() in LOOPBACK_HOSTS


def _private_ipv4(value: str) -> str | None:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return None
    if ip.version == 4 and ip.is_private and not ip.is_loopback:
        return str(ip)
    return None


def detect_lan_ip(connector=None, resolver=None) -> str | None:
    """Best-effort LAN IPv4 of this machine (e.g. 192.168.1.10).

    Primary: UDP "connect" toward a public address — no packet is sent,
    the kernel just picks the outbound interface. Fallback: resolve the
    hostname and take the first private IPv4. Both seams are injectable
    for tests. Returns None when no LAN address can be determined.
    """
    if connector is None:
        def connector():
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.connect(("8.8.8.8", 80))
                return sock.getsockname()[0]
            finally:
                sock.close()
    try:
        found = _private_ipv4(str(connector()))
        if found:
            return found
    except OSError:
        pass
    if resolver is None:
        def resolver():
            return socket.gethostbyname_ex(socket.gethostname())[2]
    try:
        for candidate in resolver():
            found = _private_ipv4(str(candidate))
            if found:
                return found
    except OSError:
        pass
    return None


TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def _tailscale_ipv4(value: str) -> str | None:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return None
    return str(ip) if ip.version == 4 and ip in TAILSCALE_NET else None


def detect_tailscale_ip(runner=None, resolver=None) -> str | None:
    """Tailscale 100.x address of this machine, if Tailscale is up.

    Primary: `tailscale ip -4` (authoritative). Fallback: hostname
    addresses inside 100.64.0.0/10. None when not installed/logged in.
    """
    if runner is None:
        def runner():
            out = subprocess.run(["tailscale", "ip", "-4"],
                                 capture_output=True, text=True, timeout=3)
            return out.stdout
    try:
        for line in str(runner()).splitlines():
            found = _tailscale_ipv4(line.strip())
            if found:
                return found
    except (OSError, subprocess.SubprocessError):
        pass
    if resolver is None:
        def resolver():
            return socket.gethostbyname_ex(socket.gethostname())[2]
    try:
        for candidate in resolver():
            found = _tailscale_ipv4(str(candidate))
            if found:
                return found
    except OSError:
        pass
    return None


TAILSCALE_STEPS_AR = [
    "ثبّت Tailscale على الكمبيوتر والموبايل (المثبّت بيجهّزه على الكمبيوتر).",
    "سجّل دخول بنفس الإيميل على الجهازين.",
    "فعّل مفتاح الشبكة المحلية هنا وأعد تشغيل الوكيل.",
    "اكتب عنوان Tailscale الظاهر هنا في تطبيق الموبايل مع كود الاقتران — هيشتغل من أي شبكة، من غير فتح أي منفذ على الإنترنت.",
]


def lan_url(port: int, scheme: str = "http", ip: str | None = None) -> str | None:
    ip = ip or detect_lan_ip()
    return f"{scheme}://{ip}:{port}" if ip else None


def read_persisted_lan(config_path: str | Path) -> dict:
    """Persisted host/insecure_lan from config.toml (defaults = loopback)."""
    path = Path(config_path)
    host, insecure = "127.0.0.1", False
    if path.is_file():
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
            agent = raw.get("agent", {})
            host = str(agent.get("host", host))
            insecure = bool(agent.get("insecure_lan", False))
        except (OSError, tomllib.TOMLDecodeError):
            pass
    return {"host": host, "insecure_lan": insecure,
            "enabled": not is_loopback(host) and insecure}


def apply_lan_setting(config_path: str | Path, enabled: bool) -> dict:
    """Persist the LAN choice; takes effect on next agent restart.

    Enabling writes host=0.0.0.0 + insecure_lan=true together (the server
    refuses a non-loopback HTTP bind without the acknowledgment);
    disabling restores loopback + insecure_lan=false. Uses the wizard's
    config patcher so first-run and Settings can never diverge.
    """
    from .wizard import patch_config_text

    path = Path(config_path)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    host = "0.0.0.0" if enabled else "127.0.0.1"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        patch_config_text(text, host=host, insecure_lan=bool(enabled)),
        encoding="utf-8")
    return read_persisted_lan(path)


def lan_status(cfg, scheme: str = "http", ip: str | None = None) -> dict:
    """Full picture for the Settings UI: persisted vs actually-bound."""
    persisted = read_persisted_lan(getattr(cfg, "config_path", "config.toml"))
    bound_host = str(getattr(cfg, "host", "127.0.0.1"))
    active = not is_loopback(bound_host)
    detected = ip or detect_lan_ip()
    return {
        "enabled": persisted["enabled"],          # saved choice
        "active": active,                          # bound right now
        "bound_host": bound_host,
        "persisted_host": persisted["host"],
        "insecure_lan": persisted["insecure_lan"],
        "restart_required": persisted["enabled"] != active,
        "lan_ip": detected,
        "lan_url": lan_url(int(getattr(cfg, "port", 8765)), scheme, detected),
        "port": int(getattr(cfg, "port", 8765)),
        # Env override would silently win over the toggle after restart.
        "env_override": bool(os.environ.get("AGENT_HOST")),
        "tailscale_ip": (ts := detect_tailscale_ip()),
        "tailscale_url": (f"{scheme}://{ts}:{int(getattr(cfg, 'port', 8765))}"
                          if ts else None),
        "tailscale_steps_ar": TAILSCALE_STEPS_AR,
    }
