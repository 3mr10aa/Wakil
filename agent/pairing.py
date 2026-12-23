"""مصدر واحد لقيم الربط: الكود، العنوان، ورابط الـQR.

العيب اللي الكود ده بيقفله: كان في مكانين بيولّدوا كود (الأمر `--pair` والشاشة)،
وكل واحد بيحسب العنوان بطريقته. فالموبايل يقدر ياخد كود من الشاشة وعنوان من
الملف وميتقابلوش. هنا الدالة `start()` هي **الوحيدة** اللي بتولّد كود وبتحدد
عنوان وبتكتب `logs/pair.txt` وبترجّع نفس القيمة اللي بتتحوّل لـQR — فالملف
والـQR ما يقدروش يختلفوا.

قاعدة العنوان: عنوان شبكة حقيقي بس. `127.0.0.1` و`localhost` مش عنوان للموبايل،
فلو مفيش شبكة بنقولها صريحة بدل ما نعرض عنوان مش شغّال.
"""
from __future__ import annotations

import time
from pathlib import Path

from .lan import detect_lan_ip, detect_tailscale_ip
from .qr import pair_uri, svg_for

NO_NETWORK_AR = ("مفيش شبكة محلية — الموبايل مش هيوصل. وصّل اللاب بـWi-Fi "
                 "أو شغّل Tailscale، وبعدها اعمل كود جديد.")

#: آخر كود اتولد — عشان الشاشة تعرض نفس الكود اللي في الملف، مش كود تاني.
_LAST: dict = {}
_LAST_TTL = 540.0          # أقل من صلاحية الكود (600 ثانية) بهامش


def pair_host(port: int) -> tuple[str | None, str]:
    """(host:port، نوعه) — شبكة محلية الأول، وبعدها Tailscale، وإلا لا شيء."""
    ip = detect_lan_ip()
    if ip:
        return f"{ip}:{port}", "lan"
    ts = detect_tailscale_ip()
    if ts:
        return f"{ts}:{port}", "tailscale"
    return None, "none"


def write_pair_file(root: Path, code: str, address: str) -> Path:
    """`logs/pair.txt`: الكود في سطر، والعنوان في سطر. مفيش أسرار هنا."""
    path = Path(root) / "logs" / "pair.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{code}\n{address or NO_NETWORK_AR}\n", encoding="utf-8")
    return path


def start(auth, root: Path, port: int, *, role: str = "trusted",
          force_new: bool = False) -> dict:
    """كود + عنوان + رابط QR + الملف — كله من نداء واحد."""
    now = time.time()
    cached = _LAST.get("value") if not force_new else None
    if cached and (now - float(_LAST.get("at", 0))) < _LAST_TTL:
        return dict(cached)

    code = auth.new_pairing_code(role=role)
    host, kind = pair_host(int(port))
    address = f"http://{host}" if host else ""
    uri = pair_uri(host, code) if host else ""
    write_pair_file(root, code, address)
    value = {
        "code": code,
        "host": host or "",
        "kind": kind,
        "address": address,
        "uri": uri,
        "svg": svg_for(uri) if uri else None,
        "message": "" if uri else NO_NETWORK_AR,
        "at": now,
    }
    _LAST["at"] = now
    _LAST["value"] = value
    return dict(value)


def current() -> dict | None:
    """آخر كود لسه صالح، من غير ما نولّد واحد جديد."""
    value = _LAST.get("value")
    if not value:
        return None
    if (time.time() - float(_LAST.get("at", 0))) >= _LAST_TTL:
        return None
    return dict(value)
