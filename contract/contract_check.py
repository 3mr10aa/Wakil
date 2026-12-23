"""فحص عقد الموافقة مقابل أي سيرفر (سيرفري أو سيرفر وهمي عند الباني).

الاستخدام:
    python contract/contract_check.py --base-url http://127.0.0.1:8765 [--cookie "sid=..."]
                                      [--contract contract/approval-contract.json]
                                      [--id-map '{"typed_missing":3,...}']
                                      [--approvals "3,4,5,6,7"] [--json-out report.json]

بيقرا الحالات المسجّلة بالحرف من ملف العقد، ويرميها بالترتيب، ويقارن:
* كود الحالة (لازم يطابق).
* مفاتيح الجسم (لازم تكون نفس المفاتيح).
* القيم القصيرة `confirm` و`confirm_text` (لازم تطابق).
* وجود `error` مش نصه (الصياغة حرّة، والمعنى هو المهم).

الـ`id` بيتغيّر من سيرفر لسيرفر، فبيتاخد من `--id-map` أو من `--approvals`. لو مفيش،
الحالة بتتخطى بصيغة واضحة، والملخص بيقول كام حالة اتفحصت فعلاً.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

COMPARE_VALUES = ("confirm", "confirm_text")


def request(base, method, path, body, cookie=None, timeout=15):
    if str(method).upper() == "GET":
        req = urllib.request.Request(base.rstrip("/") + path, method="GET")
        if cookie:
            req.add_header("Cookie", cookie)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
    return post(base, path, body, cookie=cookie, timeout=timeout)


def post(base, path, body, cookie=None, timeout=15):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if cookie:
        req.add_header("Cookie", cookie)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _body(text):
    try:
        return json.loads(text or "{}")
    except ValueError:
        return {"_raw": text}


def compare(case, status, text):
    """يرجّع ليستة فروق (فاضية = مطابق)."""
    want = case["response"]
    diffs = []
    if status != want["status"]:
        diffs.append(f"كود الحالة: متوقع {want['status']}، وصل {status}")
    got = _body(text)
    want_body = want.get("body") or {}
    if isinstance(want_body, dict) and "_raw" not in want_body:
        missing = sorted(set(want_body) - set(got))
        extra = sorted(set(got) - set(want_body))
        if missing:
            diffs.append(f"مفاتيح ناقصة: {missing}")
        if extra:
            diffs.append(f"مفاتيح زيادة: {extra}")
        for key in COMPARE_VALUES:
            if key in want_body and got.get(key) != want_body.get(key):
                diffs.append(f"{key}: متوقع {want_body.get(key)!r}، وصل {got.get(key)!r}")
        if "error" in want_body and not got.get("error"):
            diffs.append("مفيش error في الجسم والرد لازم يكون خطأ")
    expect = case.get("expect_item_keys")
    if expect:
        items = got.get("pending") or []
        if not items:
            diffs.append("مفيش عناصر pending في الرد")
        else:
            keys = set(items[0])
            missing = sorted(set(expect) - keys)
            extra = sorted(keys - set(expect))
            if missing:
                diffs.append(f"مفاتيح ناقصة في عنصر الموافقة: {missing}")
            if extra:
                diffs.append(f"مفاتيح زيادة في عنصر الموافقة: {extra}")
    return diffs


def run(base, contract, cookie=None, id_map=None, verbose=True):
    id_map = id_map or {}
    results = []
    for case in contract["cases"]:
        body = dict(case["request"].get("body") or {})
        if case.get("needs_approval"):
            aid = id_map.get(case["name"]) or body.get("id")
            if not aid:
                results.append({"name": case["name"], "skipped": "مفيش id للـapproval",
                                "diffs": []})
                if verbose:
                    print(f"• {case['name']}: اتخطّت (مفيش id)")
                continue
            body["id"] = int(aid)
        status, text = request(base, case["request"].get("method", "POST"),
                               case["request"]["path"], body, cookie=cookie)
        diffs = compare(case, status, text)
        results.append({"name": case["name"], "status": status, "diffs": diffs,
                        "body": _body(text)})
        if verbose:
            print(("✔" if not diffs else "✘") + f" {case['name']}: {status}")
            for d in diffs:
                print("    -", d)
    done = [r for r in results if "skipped" not in r]
    ok = [r for r in done if not r["diffs"]]
    if verbose:
        print(f"\nالنتيجة: {len(ok)}/{len(done)} مطابق"
              + (f" (و{len(results) - len(done)} متخطية)" if len(done) != len(results) else ""))
    return {"passed": len(ok), "checked": len(done), "results": results}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--contract", default=str(Path(__file__).with_name("approval-contract.json")))
    ap.add_argument("--cookie", default="")
    ap.add_argument("--id-map", default="")
    ap.add_argument("--approvals", default="")
    ap.add_argument("--json-out", default="")
    args = ap.parse_args(argv)
    contract = json.loads(Path(args.contract).read_text(encoding="utf-8"))
    id_map = json.loads(args.id_map) if args.id_map else {}
    if args.approvals:
        ids = [x.strip() for x in args.approvals.split(",") if x.strip()]
        need = [c["name"] for c in contract["cases"] if c.get("needs_approval")]
        id_map.update(dict(zip(need, ids)))
    out = run(args.base_url, contract, cookie=args.cookie, id_map=id_map)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
    return 0 if out["checked"] and out["passed"] == out["checked"] else 1


if __name__ == "__main__":
    sys.exit(main())
