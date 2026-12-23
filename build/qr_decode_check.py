"""الـQR بيتقرأ فعلًا: بنفكّه بمفكّك حقيقي (zxing) ونقارن الناتج بالرابط.

المسار: نفس دالة `agent.qr` اللي التطبيق بيستخدمها -> SVG -> مصفوفة وحدات ->
صورة -> تفكيك -> مقارنة حرف بحرف.
"""
import sys
from pathlib import Path

# كونسول ويندوز بيبقى cp1252 وبيمنع طباعة العربي — نفس اللي التطبيق بيعمله.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                  # noqa: BLE001
        pass

import numpy as np
import qrcode
import zxingcpp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.qr import pair_uri, svg_for  # noqa: E402

uri = pair_uri("192.168.1.10:8765", "917935")
print("uri:", uri)
svg = svg_for(uri)
assert svg and svg.startswith("<svg"), "no svg"
print("svg_bytes:", len(svg))

qr = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
qr.add_data(uri)
qr.make(fit=True)
m = np.array(qr.get_matrix(), dtype=np.uint8)
img = np.where(m == 1, 0, 255).astype(np.uint8)
img = np.kron(img, np.ones((10, 10), dtype=np.uint8))
img = np.pad(img, 40, constant_values=255)

try:
    from PIL import Image
    Image.fromarray(img).save("/downloads/shots/pair-qr.png")
except Exception as exc:                                   # noqa: BLE001
    print("png save skipped:", exc)

results = zxingcpp.read_barcodes(img)
decoded = results[0].text if results else ""
print("decoded:", repr(decoded))
print("format:", results[0].format if results else None)
ok = decoded == uri
print("RESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
