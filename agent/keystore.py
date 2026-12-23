"""مخزن مفاتيح المزودين، مشفّر، جوّه مجلد البرنامج.

قرار أمرو (٢٢ ديسمبر ٢٠٢٦): المفاتيح تتخزن على جهازه، مشفّرة، جوّه مجلد
البرنامج، وصفحة المفاتيح تعرض مفتاح مقنّع، نقطة حالة، آخر فحص، آخر نجاح،
استبدال في مكانه، وحذف بتأكيد.

حاجتين لازم تتقال هنا بصراحة، لأنهم الفرق بين تشفير حقيقي وشكل تشفير:

* **ويندوز: DPAPI** (`CryptProtectData` بنطاق المستخدم و`CRYPTPROTECT_UI_FORBIDDEN`).
  النص المشفّر مربوط بحساب ويندوز اللي كتبه. مفيش كلمة سر تتطلب، ومفيش ملف
  مفتاح جنبه، ونسخ الملف لحساب أو جهاز تاني ما بيفتحوش. ده اللي بيشتغل عنده.
* **غير ويندوز: AES-GCM** من `cryptography` بمفتاح رئيسي ٣٢ بايت في ملف
  (`0600`). ده للاختبار على لينكس بس. حده الحقيقي: الملف والمفتاح الرئيسي على
  نفس القرص، فاللي قارئ المجلد كله يقدر يفكّه. بيخلي المفاتيح مش نص صريح،
  ومش أكتر من كده، وبيتقول كده.

لو مفيش ولا واحد منهم، المخزن **بيرفض يكتب** ويقول السبب. عمرو ما بيكتب نص
صريح.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = 1
ENTROPY = b"wakil-keys-v1"
MASK_CHAR = "•"

STATUS_LABELS = {
    "untested": "لسه ما اتفحصش",
    "ok": "شغال",
    "invalid": "المفتاح مرفوض",
    "quota": "الحد خلص",
    "unreachable": "مش واصل للمزود",
}


class KeystoreError(RuntimeError):
    """مشكلة في المخزن نفسه — بتتقال للمستخدم كسطر واحد."""


# --------------------------------------------------------------------- DPAPI
def _dpapi():
    """(protect, unprotect) على ويندوز، أو None لو إحنا مش على ويندوز."""
    if os.name != "nt":
        return None
    import ctypes
    import ctypes.wintypes as wt

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN

    def _in(data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        return Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _entropy():
        return _in(ENTROPY)

    def protect(data: bytes) -> bytes:
        src, _keep = _in(data)
        ent, _keep2 = _entropy()
        out = Blob()
        ok = crypt32.CryptProtectData(ctypes.byref(src), None,
                                      ctypes.byref(ent), None, None, flags,
                                      ctypes.byref(out))
        if not ok:
            raise KeystoreError("التشفير فشل (كود %d)" % kernel32.GetLastError())
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            kernel32.LocalFree(out.pbData)

    def unprotect(blob: bytes) -> bytes:
        src, _keep = _in(blob)
        ent, _keep2 = _entropy()
        out = Blob()
        ok = crypt32.CryptUnprotectData(ctypes.byref(src), None,
                                        ctypes.byref(ent), None, None, flags,
                                        ctypes.byref(out))
        if not ok:
            raise KeystoreError(
                "ملف المفاتيح مشفّر بحساب ويندوز تاني، فمش هيفتح هنا")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            kernel32.LocalFree(out.pbData)

    return protect, unprotect


# -------------------------------------------------------------------- AES-GCM
def _aesgcm(key_path: Path):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except Exception:                                    # noqa: BLE001
        return None

    def _master(create: bool) -> bytes | None:
        if key_path.is_file():
            raw = key_path.read_bytes()
            return raw if len(raw) == 32 else None
        if not create:
            return None
        raw = os.urandom(32)
        key_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = key_path.with_suffix(".tmp")
        tmp.write_bytes(raw)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, key_path)
        return raw

    def protect(data: bytes) -> bytes:
        master = _master(create=True)
        if master is None:
            raise KeystoreError("مفتاح التشفير المحلي تالف")
        nonce = os.urandom(12)
        return nonce + AESGCM(master).encrypt(nonce, data, ENTROPY)

    def unprotect(blob: bytes) -> bytes:
        master = _master(create=False)
        if master is None or len(blob) <= 12:
            raise KeystoreError("مفيش مفتاح تشفير محلي يفتح الملف ده")
        try:
            return AESGCM(master).decrypt(blob[:12], blob[12:], ENTROPY)
        except Exception:                                # noqa: BLE001
            raise KeystoreError("ملف المفاتيح مش فاتح بمفتاح التشفير الموجود")

    return protect, unprotect


def _protector(root: Path, forced: str | None = None):
    """(name, protect, unprotect) أو (name, None, None) لو مفيش تشفير."""
    dpapi = _dpapi()
    aes = None if dpapi else _aesgcm(root / "keys" / "master.key")
    order = [forced] if forced else (["dpapi", "aesgcm"] if dpapi else ["aesgcm"])
    for name in order:
        if name == "dpapi" and dpapi:
            return "dpapi", dpapi[0], dpapi[1]
        if name == "aesgcm" and aes:
            return "aesgcm", aes[0], aes[1]
    return (forced or "none"), None, None


# ------------------------------------------------------------------- masking
def mask(key: str) -> str:
    text = (key or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return MASK_CHAR * 4 + text[-2:]
    return text[:4] + "…" + text[-4:]


def fingerprint(key: str) -> str:
    return hashlib.sha256((key or "").encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------- the store
class KeyStore:
    """مفاتيح على القرص، مشفّرة، وبتقرأ منها النسخة اللي بتتكلم مع المزود."""

    def __init__(self, root: str | Path, protector: str | None = None) -> None:
        self.root = Path(root)
        self.dir = self.root / "keys"
        self.path = self.dir / "keys.bin"
        self._forced = protector
        self._name, self._protect, self._unprotect = _protector(self.root, protector)
        self._cache: list[dict] | None = None

    # -- what the app shows about the store itself ---------------------
    def describe(self) -> dict:
        return {
            "available": self._protect is not None,
            "protector": self._name,
            "path": str(self.path),
            "path_short": ("keys\\keys.bin" if os.name == "nt" else "keys/keys.bin"),
            "protector_line": ("مشفّر بمفتاح حساب ويندوز بتاعك (DPAPI)"
                               if self._name == "dpapi" else
                               "مشفّر بمفتاح محلي في نفس المجلد (لينكس/اختبار)"
                               if self._name == "aesgcm" else
                               "مفيش تشفير متاح على النظام ده — مش هيتخزن مفتاح"),
        }

    # -- envelope -------------------------------------------------------
    def _read_envelope(self) -> dict | None:
        if not self.path.is_file():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise KeystoreError("ملف المفاتيح تالف ومش مقروء: %s" % exc)
        if not isinstance(data, dict) or not data.get("blob"):
            raise KeystoreError("ملف المفاتيح مش بالشكل المتوقع")
        return data

    def _load(self) -> list[dict]:
        if self._cache is not None:
            return self._cache
        env = self._read_envelope()
        if env is None:
            self._cache = []
            return self._cache
        if self._unprotect is None:
            raise KeystoreError(
                "الملف مشفّر بـ%s ومفيش فاكّ تشفير على النظام ده" % env.get("protector"))
        blob = base64.b64decode(env["blob"])
        try:
            payload = json.loads(self._unprotect(blob).decode("utf-8"))
        except KeystoreError:
            raise
        except Exception as exc:                          # noqa: BLE001
            raise KeystoreError("فك تشفير المفاتيح فشل: %s" % exc)
        items = payload.get("items") if isinstance(payload, dict) else None
        self._cache = [i for i in (items or []) if isinstance(i, dict)]
        return self._cache

    def _save(self, items: list[dict]) -> None:
        if self._protect is None:
            raise KeystoreError(
                "مفيش تشفير متاح على النظام ده، فمش هيتخزن مفتاح هنا. "
                "على ويندوز التخزين بيستخدم حسابك.")
        self.dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"items": items}, ensure_ascii=False).encode("utf-8")
        blob = self._protect(payload)
        env = {"version": VERSION, "protector": self._name,
               "written_at": int(time.time()),
               "blob": base64.b64encode(blob).decode("ascii")}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(env, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)
        self._cache = items

    # -- public view ----------------------------------------------------
    @staticmethod
    def _public(item: dict) -> dict:
        return {
            "id": item.get("id", ""),
            "provider": item.get("provider", ""),
            "label": item.get("label", ""),
            "masked": item.get("masked", ""),
            "fingerprint": item.get("fingerprint", ""),
            "status": item.get("status", "untested"),
            "status_label": STATUS_LABELS.get(item.get("status", "untested"), ""),
            "last_check": item.get("last_check", 0),
            "last_success": item.get("last_success", 0),
            "last_error": item.get("last_error", ""),
            "added_at": item.get("added_at", 0),
        }

    def items(self) -> list[dict]:
        try:
            return [self._public(i) for i in self._load()]
        except KeystoreError:
            raise

    def get(self, provider: str) -> str:
        """المفتاح الصريح — للنداء بس، مش للعرض."""
        wanted = (provider or "").strip().lower()
        for item in self._load():
            if str(item.get("provider", "")).strip().lower() == wanted:
                return str(item.get("key", ""))
        return ""

    def has(self, provider: str) -> bool:
        return bool(self.get(provider))

    # -- mutations ------------------------------------------------------
    def add(self, provider: str, key: str, label: str = "") -> dict:
        provider = (provider or "").strip()
        key = (key or "").strip()
        if not provider:
            raise KeystoreError("اختار المزود الأول")
        if len(key) < 8:
            raise KeystoreError("المفتاح قصير جداً — اتأكد إنك لصقت المفتاح كامل")
        if any(ch.isspace() for ch in key):
            raise KeystoreError("المفتاح فيه مسافة — امسحها والصق تاني")
        items = list(self._load())
        now = int(time.time())
        same = next((i for i in items
                     if str(i.get("provider", "")).lower() == provider.lower()), None)
        if same is not None:
            same.update({"key": key, "masked": mask(key),
                         "fingerprint": fingerprint(key),
                         "label": label or same.get("label", ""),
                         "status": "untested", "last_check": 0,
                         "last_success": 0, "last_error": "",
                         "replaced_at": now})
            result = self._public(same)
        else:
            item = {"id": "key-" + hashlib.sha256(
                        (provider + str(now) + os.urandom(8).hex()).encode()).hexdigest()[:12],
                    "provider": provider, "label": label,
                    "key": key, "masked": mask(key),
                    "fingerprint": fingerprint(key),
                    "status": "untested", "last_check": 0, "last_success": 0,
                    "last_error": "", "added_at": now}
            items.append(item)
            result = self._public(item)
        self._save(items)
        return result

    def remove(self, ident: str) -> bool:
        items = [i for i in self._load() if i.get("id") != ident]
        if len(items) == len(self._load()):
            return False
        self._save(items)
        return True

    def set_status(self, ident: str, status: str, message: str = "") -> dict | None:
        items = list(self._load())
        for item in items:
            if item.get("id") == ident:
                now = int(time.time())
                item["status"] = status
                item["last_check"] = now
                item["last_error"] = message
                if status == "ok":
                    item["last_success"] = now
                self._save(items)
                return self._public(item)
        return None


# --------------------------------------------------------------- the check
def _http_status(url: str, headers: dict, timeout: float = 12.0) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:   # noqa: S310
            body = resp.read(4000).decode("utf-8", "replace")
            return int(getattr(resp, "status", 200) or 200), body
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(4000).decode("utf-8", "replace")
        except Exception:                                # noqa: BLE001
            body = ""
        return int(exc.code), body
    except Exception as exc:                             # noqa: BLE001
        return 0, str(exc)


def check_key(provider, key: str, timeout: float = 12.0) -> dict:
    """نداء حقيقي صغير للمزود: شغال / مرفوض / الحد خلص / مش واصل.

    مفيش نص خطأ خام بيطلع للشاشة؛ الحالة وجملة عربية واحدة بس.
    """
    base = str(getattr(provider, "base_url", "") or "").rstrip("/")
    kind = str(getattr(provider, "kind", "openai") or "openai").lower()
    if not base:
        return {"status": "unreachable", "message": "المزود ملوش عنوان"}
    if kind == "ollama":
        code, _ = _http_status(base.replace("/v1", "") + "/api/tags", {}, timeout)
    elif kind == "anthropic":
        code, body = _http_status(base + "/models",
                                  {"x-api-key": key,
                                   "anthropic-version": "2023-06-01"}, timeout)
    else:
        code, body = _http_status(base + "/models",
                                  {"Authorization": "Bearer " + key}, timeout)
    if code == 0:
        return {"status": "unreachable", "message": "مش واصل للمزود من الشبكة دي"}
    if 200 <= code < 300:
        return {"status": "ok", "message": "المفتاح شغال"}
    if code in (401, 403):
        return {"status": "invalid", "message": "المزود رفض المفتاح"}
    if code == 429:
        return {"status": "quota", "message": "حد الاستخدام خلص دلوقتي"}
    if code == 400:
        low = (body or "").lower()
        if "api key" in low or "api_key" in low or "invalid key" in low:
            return {"status": "invalid", "message": "المزود رفض المفتاح"}
        return {"status": "unreachable", "message": "المزود رفض الطلب"}
    if code >= 500:
        return {"status": "unreachable", "message": "المزود عنده مشكلة دلوقتي"}
    return {"status": "unreachable", "message": "رد غير متوقع من المزود (%d)" % code}


_STORES: dict[str, KeyStore] = {}


def store(root: str | Path | None = None) -> KeyStore:
    """المخزن الواحد لكل مجلد برنامج، ومشترك مع الراوتر."""
    base = Path(root) if root is not None else None
    if base is None:
        from .config import Config
        base = Path(Config.package_root())
    key = str(base)
    if key not in _STORES:
        _STORES[key] = KeyStore(base)
    return _STORES[key]


def key_for(root: str | Path | None, provider: str) -> str:
    try:
        return store(root).get(provider)
    except KeystoreError:
        return ""
