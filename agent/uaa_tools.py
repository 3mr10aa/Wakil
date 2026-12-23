"""UAA 1.1 tool implementations (kept out of tools.py to keep that file reviewable)."""
from __future__ import annotations

import csv
import io
import json
import statistics
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

from .redact import redact
from .security import UnsafeTarget, validate_remote_url

MAX_PROFILE_BYTES = 8 * 1024 * 1024
MAX_PROFILE_ROWS = 200_000
MAX_HTTP_BODY = 100_000
MAX_HTTP_RESPONSE = 200_000
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
# Hop-by-hop / identity headers the model must not set by itself.
BLOCKED_HEADERS = {"host", "content-length", "connection", "transfer-encoding"}


class UAAToolError(RuntimeError):
    pass


def _num(v: str):
    try:
        f = float(str(v).replace(",", "").strip())
    except ValueError:
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _profile_rows(rows: list[dict]) -> dict:
    cols: list[str] = []
    for r in rows[:1000]:
        for k in r:
            if k not in cols:
                cols.append(k)
    report = {}
    for c in cols:
        vals = [r.get(c) for r in rows]
        present = [v for v in vals if v not in (None, "")]
        nums = [x for x in (_num(v) for v in present) if x is not None]
        info: dict = {"nulls": len(vals) - len(present), "distinct": len({str(v) for v in present})}
        if present and len(nums) >= 0.9 * len(present):
            info["type"] = "number"
            info.update(min=min(nums), max=max(nums), mean=round(statistics.fmean(nums), 4),
                        median=statistics.median(nums), sum=round(sum(nums), 4))
        else:
            info["type"] = "text"
            info["top"] = [[k, n] for k, n in Counter(str(v)[:60] for v in present).most_common(5)]
        report[c] = info
    return {"rows": len(rows), "columns": report}


def data_profile(path: Path) -> str:
    """Profile a CSV/TSV/JSON file: shape, types, nulls, numeric stats, top values."""
    if not path.is_file():
        raise UAAToolError("الملف غير موجود.")
    if path.stat().st_size > MAX_PROFILE_BYTES:
        raise UAAToolError("الملف أكبر من 8MB؛ قسّمه أو استخدم run_python.")
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UAAToolError(f"JSON غير صالح: {exc}") from exc
        if isinstance(data, dict):
            for v in data.values():
                if isinstance(v, list) and v and isinstance(v[0], dict):
                    data = v
                    break
        if not (isinstance(data, list) and data and all(isinstance(r, dict) for r in data[:50])):
            raise UAAToolError("JSON لازم يكون قائمة سجلات (objects) أو يحتوي واحدة.")
        rows = [{k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                 for k, v in r.items()} for r in data[:MAX_PROFILE_ROWS]]
    elif suffix in (".csv", ".tsv", ".txt"):
        delim = "\t" if suffix == ".tsv" else (csv.Sniffer().sniff(text[:4096], ",;\t|").delimiter
                                                if text.strip() else ",")
        rows = []
        for i, r in enumerate(csv.DictReader(io.StringIO(text), delimiter=delim)):
            if i >= MAX_PROFILE_ROWS:
                break
            rows.append({(k or "").strip(): v for k, v in r.items()})
    else:
        raise UAAToolError("الصيغة مش مدعومة: CSV / TSV / JSON فقط (حوّل غيرها بـ convert_document).")
    if not rows:
        raise UAAToolError("لا توجد صفوف.")
    return json.dumps(_profile_rows(rows), ensure_ascii=False, indent=1)


def http_request(method: str, url: str, headers_json: str = "", body: str = "",
                 allow_private: bool = False) -> str:
    """One bounded HTTP call. No redirects are followed (a 3xx is returned as-is)."""
    method = (method or "GET").upper().strip()
    if method not in HTTP_METHODS:
        raise UAAToolError(f"الميثود غير مدعومة: {method}")
    try:
        target = validate_remote_url(url, allow_private)
    except UnsafeTarget as exc:
        raise UAAToolError(f"تم رفض الوجهة: {exc}") from exc
    headers = {"User-Agent": "UAA/1.1"}
    if headers_json:
        try:
            parsed = json.loads(headers_json)
        except json.JSONDecodeError as exc:
            raise UAAToolError("headers_json لازم يكون JSON object.") from exc
        if not isinstance(parsed, dict):
            raise UAAToolError("headers_json لازم يكون JSON object.")
        for k, v in parsed.items():
            if str(k).lower() in BLOCKED_HEADERS or "\n" in str(k) + str(v) or "\r" in str(k) + str(v):
                raise UAAToolError(f"ترويسة غير مسموحة: {k}")
            headers[str(k)] = str(v)
    data = None
    if body:
        if method == "GET":
            raise UAAToolError("GET ما بتاخدش body.")
        if len(body) > MAX_HTTP_BODY:
            raise UAAToolError("الـbody أكبر من الحد المسموح.")
        data = body.encode("utf-8")
        headers.setdefault("Content-Type", "application/json")

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    req = urllib.request.Request(target, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        resp = opener.open(req, timeout=20)
        status, rheaders = getattr(resp, "status", 200), resp.headers
        raw = resp.read(MAX_HTTP_RESPONSE + 1)
        resp.close()
    except urllib.error.HTTPError as exc:
        status, rheaders = exc.code, exc.headers
        raw = exc.read(MAX_HTTP_RESPONSE + 1) if hasattr(exc, "read") else b""
    except Exception as exc:
        raise UAAToolError(f"تعذر الاتصال: {type(exc).__name__}: {exc}") from exc
    truncated = len(raw) > MAX_HTTP_RESPONSE
    text = raw[:MAX_HTTP_RESPONSE].decode("utf-8", "replace")
    out = {"status": status, "content_type": (rheaders.get("Content-Type", "") if rheaders else ""),
           "truncated": truncated, "body": text}
    if status in (301, 302, 303, 307, 308) and rheaders:
        out["location"] = rheaders.get("Location", "")
    return redact(json.dumps(out, ensure_ascii=False))
