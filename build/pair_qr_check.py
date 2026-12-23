"""الملف والـQR ما يختلفوش: مقارنة حرف بحرف.

بيتأكد من تلات حالات:
1. شبكة محلية: `logs/pair.txt` = كود + `http://IP:PORT`، والـQR = نفس الكود ونفس
   العنوان بصيغة `wakil://pair?host=IP:PORT&code=NNNNNN`.
2. Tailscale بس: نفس الحكاية بعنوان 100.x.
3. مفيش شبكة: مفيش QR، والملف بيقولها صريحة — ومش بيعرض 127.0.0.1.

    python build/pair_qr_check.py
"""
from __future__ import annotations

import sys
import tempfile

# كونسول ويندوز بيبقى cp1252 وبيمنع طباعة العربي — نفس اللي التطبيق بيعمله.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                  # noqa: BLE001
        pass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import pairing  # noqa: E402
from agent.auth import Auth  # noqa: E402
from agent.qr import pair_uri, svg_for  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("  " + detail if detail else ""))
    if not ok:
        failures.append(name)


def run_case(label, lan, tail, port=8765):
    tmp = Path(tempfile.mkdtemp(prefix="pair-"))
    auth = Auth(tmp / "auth.db")
    pairing._LAST.clear()
    real_lan, real_ts = pairing.detect_lan_ip, pairing.detect_tailscale_ip
    pairing.detect_lan_ip = lambda: lan
    pairing.detect_tailscale_ip = lambda: tail
    try:
        info = pairing.start(auth, tmp, port)
    finally:
        pairing.detect_lan_ip, pairing.detect_tailscale_ip = real_lan, real_ts

    lines = (tmp / "logs" / "pair.txt").read_text(encoding="utf-8").splitlines()
    code_in_file, addr_in_file = lines[0], lines[1]
    print(f"-- {label}: file={lines!r} uri={info['uri']!r}")

    check(f"{label}: code is 6 digits", len(code_in_file) == 6 and code_in_file.isdigit())
    check(f"{label}: code in file == code in payload", code_in_file == info["code"])

    if lan or tail:
        expected_host = f"{lan or tail}:{port}"
        expected_uri = f"wakil://pair?host={expected_host}&code={code_in_file}"
        check(f"{label}: file address is http://{expected_host}",
              addr_in_file == f"http://{expected_host}", addr_in_file)
        # المقارنة الحرفية المطلوبة: نفس القيمة اللي في الملف هي اللي في الـQR
        check(f"{label}: QR payload == built from the file, char by char",
              info["uri"] == expected_uri, info["uri"])
        check(f"{label}: payload built from file lines matches",
              pair_uri(addr_in_file, code_in_file) == info["uri"])
        check(f"{label}: svg present", bool(info.get("svg")) and info["svg"].startswith("<svg"))
        check(f"{label}: svg is the same for the same uri",
              info["svg"] == svg_for(expected_uri))
        check(f"{label}: no loopback in payload", "127.0.0.1" not in info["uri"]
              and "localhost" not in info["uri"])
    else:
        check(f"{label}: no QR", not info.get("svg") and info["uri"] == "")
        check(f"{label}: file says it plainly, no dead address",
              "127.0.0.1" not in addr_in_file and "localhost" not in addr_in_file
              and "شبكة" in addr_in_file, addr_in_file)
    auth.close()


run_case("lan", "192.168.1.10", None)
run_case("tailscale", None, "100.101.102.103")
run_case("no-network", None, None)

print()
if failures:
    print("FAILED:", failures)
    sys.exit(1)
print("pair_qr_check OK: the file and the QR carry the same code and address")
