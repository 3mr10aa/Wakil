"""QR للربط: نفس القيمة اللي الموبايل بيفكّها من الكاميرا.

الصيغة اللي تطبيق الموبايل بيفهمها بالحرف:

    wakil://pair?host=<host:port>&code=<6 digits>

- ``host`` عنوان بلا ``http://`` وبلا أي مسار (IP محلي، أو 10.x بتاع Tailscale).
- ``code`` نفس الـ٦ أرقام اللي ``logs/pair.txt`` بيكتبها.

المولّد هنا **سيرفر-سايد**: بيرجّع SVG جاهز، فمفيش مكتبة جافاسكريبت ولا اتصال
بأي CDN، والتطبيق بيفضل ملف واحد بلا إنترنت. لو مكتبة ``qrcode`` مش موجودة،
الدالة بترجّع None وبنقولها صريحة بدل ما نعرض مربع فاضي.
"""
from __future__ import annotations

from urllib.parse import quote

SCHEME = "wakil://pair"


def pair_uri(host: str, code: str) -> str:
    """الرابط اللي بيتحط في الـQR — وده نفسه اللي بيتكتب في الملف."""
    host = (host or "").strip()
    for prefix in ("http://", "https://"):
        if host.lower().startswith(prefix):
            host = host[len(prefix):]
    host = host.rstrip("/")
    if "/" in host:
        host = host.split("/", 1)[0]
    return f"{SCHEME}?host={quote(host, safe='.:-_')}&code={quote(str(code).strip(), safe='')}"


def svg_for(text: str, *, scale: int = 6, border: int = 2) -> str | None:
    """SVG أسود على أبيض، مربعات بلا حدود — يتقري بالكاميرا على أي خلفية."""
    try:
        import qrcode
    except Exception:                                  # noqa: BLE001
        return None
    try:
        qr = qrcode.QRCode(border=border,
                           error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(text)
        qr.make(fit=True)
        matrix = qr.get_matrix()
    except Exception:                                  # noqa: BLE001
        return None
    n = len(matrix)
    size = n * scale
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'width="{size}" height="{size}" role="img" aria-label="QR">',
        f'<rect width="{size}" height="{size}" fill="#fff"/>',
        '<path fill="#000" d="',
    ]
    for y, row in enumerate(matrix):
        x = 0
        while x < n:
            if row[x]:
                start = x
                while x < n and row[x]:
                    x += 1
                parts.append(f"M{start * scale} {y * scale}h{(x - start) * scale}v{scale}h-{(x - start) * scale}z")
            else:
                x += 1
    parts.append('"/></svg>')
    return "".join(parts)
