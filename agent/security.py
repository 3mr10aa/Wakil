"""Security helpers shared by browser and web tools."""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit


class UnsafeTarget(ValueError):
    pass


def validate_remote_url(url: str, allow_private: bool = False) -> str:
    """Validate outbound HTTP(S) targets and reject local-network SSRF by default.

    The URL must not contain credentials, control characters, or a non-HTTP
    scheme. DNS results are checked as well as literal IP addresses.
    """
    if not isinstance(url, str) or not url or any(ord(c) < 32 for c in url):
        raise UnsafeTarget("الرابط غير صالح.")
    try:
        parsed = urlsplit(url.strip())
        if parsed.scheme.lower() not in {"http", "https"}:
            raise UnsafeTarget("مسموح بروابط HTTP وHTTPS فقط.")
        if parsed.username or parsed.password or not parsed.hostname:
            raise UnsafeTarget("الرابط لا يمكن أن يحتوي بيانات دخول أو يكون بلا اسم مضيف.")
        host = parsed.hostname.rstrip(".").lower()
        if not allow_private:
            if host in {"localhost", "metadata.google.internal"} or host.endswith(
                    (".localhost", ".local", ".internal", ".lan")):
                raise UnsafeTarget("الوصول لعناوين الشبكة المحلية مقفول افتراضياً.")
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                ip = None
            if ip is not None and not ip.is_global:
                raise UnsafeTarget("الوصول لعناوين IP الخاصة أو المحلية مقفول افتراضياً.")
            if ip is None:
                # Resolve all A/AAAA records to prevent obvious DNS-to-private SSRF.
                try:
                    records = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                                                 type=socket.SOCK_STREAM)
                except OSError:
                    records = []
                for record in records:
                    address = record[4][0].split("%", 1)[0]
                    try:
                        if not ipaddress.ip_address(address).is_global:
                            raise UnsafeTarget("اسم النطاق يشير إلى عنوان شبكة خاصة/محلية.")
                    except ValueError:
                        continue
        # Accessing .port validates malformed ports.
        _ = parsed.port
        return url.strip()
    except UnsafeTarget:
        raise
    except ValueError as exc:
        raise UnsafeTarget("الرابط أو المنفذ غير صالح.") from exc
