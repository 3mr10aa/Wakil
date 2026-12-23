"""v0.4 completeness layer: TTS, vision, computer-use, documents, sandbox,
deep research, commerce preparation, organization, backup, health, MCP plugins.

Honest limits: no OS-level sandbox, no phone calls, no stored payment cards,
Windows computer-use needs Windows; elsewhere tools say so plainly.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import platform
import re
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET


class CompleteError(RuntimeError):
    """Tool-layer error. ``compensated`` = the effect was rolled back;
    ``uncertain`` = the effect may have happened (never auto-retry)."""
    compensated = False
    uncertain = False
    evidence = ""


# ---------- TTS ----------
def tts_status(cfg) -> dict:
    piper = shutil.which("piper") or getattr(cfg, "piper_path", "")
    return {"piper": bool(piper and Path(str(piper)).exists()) if piper else False,
            "browser_speech": True,
            "note": "الرد الصوتي: Piper محلي إن ثُبّت، وإلا نطق المتصفح/الموبايل."}


def tts_synthesize(cfg, text: str, out: Path) -> str:
    piper = shutil.which("piper") or getattr(cfg, "piper_path", "")
    model = getattr(cfg, "piper_model", "")
    if not piper or not model or not Path(str(model)).exists():
        return "TTS محلي غير مهيأ (Piper/نموذج صوت). استخدم نطق المتصفح من الواجهة."
    out.parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.run([str(piper), "--model", str(model), "--output_file", str(out)],
                       input=text.encode(), capture_output=True, timeout=120)
    if p.returncode != 0 or not out.exists():
        raise CompleteError("فشل Piper: " + p.stderr.decode(errors="ignore")[:300])
    return f"تم توليد الصوت: {out.name} ({out.stat().st_size} بايت)"


# ---------- Vision ----------
def vision_describe(cfg, image: Path, prompt: str, providers) -> str:
    if not image.exists():
        raise CompleteError("الصورة غير موجودة.")
    b64 = base64.b64encode(image.read_bytes()).decode()
    mime = "image/png" if image.suffix.lower() == ".png" else "image/jpeg"
    messages = [{"role": "user", "content": [
        {"type": "text", "text": prompt or "صِف الشاشة/الصورة بالعربي واذكر العناصر المهمة."},
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]}]
    return providers.chat(messages, task="vision")


# ---------- Computer use (Windows-first) ----------
def _ps(script: str, timeout: int = 30) -> str:
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if platform.system() != "Windows" or not exe:
        raise CompleteError("أدوات التحكم بالكمبيوتر تحتاج ويندوز فعلياً؛ غير متاحة على هذا النظام.")
    # من غير CREATE_NO_WINDOW كل نداء بيفتح نافذة PowerShell على شاشته
    # (أمرو شافها في التاسك مانجر، 2026-12-23). مفيش نافذة، ومفيش وميض.
    _flags = 0
    _startup = None
    if os.name == "nt":
        _flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        _startup = subprocess.STARTUPINFO()
        _startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        _startup.wShowWindow = 0  # SW_HIDE
    from . import oplog
    _t0 = time.time()
    p = subprocess.run([exe, "-NoProfile", "-Command", script],
                       capture_output=True, text=True, timeout=timeout,
                       creationflags=_flags, startupinfo=_startup)
    _ms = int((time.time() - _t0) * 1000)
    oplog.emit("cmd", "powershell (مخفي)", level="info" if p.returncode == 0 else "error",
               exit=p.returncode, ms=_ms, chars=len(script))
    if p.returncode != 0:
        raise CompleteError((p.stderr or p.stdout)[:400])
    return p.stdout.strip()


def computer_windows() -> str:
    return _ps("Get-Process | Where-Object {$_.MainWindowTitle} | "
               "Select-Object ProcessName,Id,MainWindowTitle | ConvertTo-Json -Compress") or "[]"


def computer_open_app(name: str) -> str:
    if not re.fullmatch(r"[\w .\-]{1,60}", name or ""):
        raise CompleteError("اسم التطبيق غير صالح.")
    return _ps(f"Start-Process -FilePath '{name}'; 'تم فتح {name}'")


def clipboard_get() -> str:
    return _ps("Get-Clipboard -Raw")[:8000]


def clipboard_set(text: str) -> str:
    b64 = base64.b64encode(text.encode()).decode()
    return _ps(f"[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64}')) | Set-Clipboard; 'تم النسخ'")


def screenshot(out: Path) -> str:
    out.parent.mkdir(parents=True, exist_ok=True)
    script = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
              "$b=[Windows.Forms.SystemInformation]::VirtualScreen; "
              "$bmp=New-Object Drawing.Bitmap $b.Width,$b.Height; "
              "$g=[Drawing.Graphics]::FromImage($bmp); "
              "$g.CopyFromScreen($b.Location,[Drawing.Point]::Empty,$b.Size); "
              f"$bmp.Save('{out}'); 'saved'")
    _ps(script, timeout=60)
    return f"لقطة شاشة: {out.name}"


# ---------- Documents (stdlib docx/xlsx/csv, optional pypdf) ----------
def _xml_text(data: bytes, tag_suffix: str) -> list[str]:
    root = ET.fromstring(data)
    return [el.text or "" for el in root.iter() if el.tag.endswith(tag_suffix)]


def doc_read(path: Path) -> str:
    suf = path.suffix.lower()
    if suf in {".txt", ".md", ".csv", ".json", ".log"}:
        return path.read_text(encoding="utf-8", errors="ignore")[:60000]
    if suf == ".pdf":
        try:
            from pypdf import PdfReader  # type: ignore
        except Exception:
            raise CompleteError("قراءة PDF تحتاج pypdf: pip install pypdf")
        return "\n".join((p.extract_text() or "") for p in PdfReader(str(path)).pages)[:60000]
    if suf == ".docx":
        with zipfile.ZipFile(path) as z:
            paras = []
            root = ET.fromstring(z.read("word/document.xml"))
            for p in root.iter():
                if p.tag.endswith("}p"):
                    paras.append("".join(t.text or "" for t in p.iter() if t.tag.endswith("}t")))
            return "\n".join(paras)[:60000]
    if suf == ".xlsx":
        with zipfile.ZipFile(path) as z:
            shared = []
            if "xl/sharedStrings.xml" in z.namelist():
                root = ET.fromstring(z.read("xl/sharedStrings.xml"))
                for si in root:
                    shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
            rows = []
            sheet = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))[0]
            root = ET.fromstring(z.read(sheet))
            for row in root.iter():
                if row.tag.endswith("}row"):
                    cells = []
                    for c in row:
                        v = next((e.text for e in c if e.tag.endswith("}v")), "")
                        inline = "".join(e.text or "" for e in c.iter() if e.tag.endswith("}t"))
                        cells.append(shared[int(v)] if c.get("t") == "s" and v not in (None, "")
                                     else (inline or v or ""))
                    rows.append(",".join(cells))
            return "\n".join(rows)[:60000]
    raise CompleteError(f"صيغة غير مدعومة: {suf}")


def _zip_write(path: Path, files: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _doc_write_to(path: Path, content: str) -> str:
    suf = path.suffix.lower()
    if suf in {".txt", ".md", ".csv", ".json"}:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    elif suf == ".docx":
        paras = "".join(f"<w:p><w:r><w:t xml:space='preserve'>{_esc(l)}</w:t></w:r></w:p>"
                        for l in content.splitlines() or [""])
        _zip_write(path, {
            "[Content_Types].xml": "<?xml version='1.0'?><Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'><Default Extension='rels' ContentType='application/vnd.openxmlformats-package.relationships+xml'/><Default Extension='xml' ContentType='application/xml'/><Override PartName='/word/document.xml' ContentType='application/vnd.openxmlformats-officedocument.wordprocessingml.document+xml'/></Types>",
            "_rels/.rels": "<?xml version='1.0'?><Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'><Relationship Id='rId1' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument' Target='word/document.xml'/></Relationships>",
            "word/document.xml": f"<?xml version='1.0'?><w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'><w:body>{paras}</w:body></w:document>"})
    elif suf == ".xlsx":
        rows = list(csv.reader(io.StringIO(content)))
        def col(i):
            s = ""
            i += 1
            while i:
                i, r = divmod(i - 1, 26)
                s = chr(65 + r) + s
            return s
        body = ""
        for ri, row in enumerate(rows, 1):
            cells = "".join(f"<c r='{col(ci)}{ri}' t='inlineStr'><is><t>{_esc(v)}</t></is></c>"
                            for ci, v in enumerate(row))
            body += f"<row r='{ri}'>{cells}</row>"
        _zip_write(path, {
            "[Content_Types].xml": "<?xml version='1.0'?><Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'><Default Extension='rels' ContentType='application/vnd.openxmlformats-package.relationships+xml'/><Default Extension='xml' ContentType='application/xml'/><Override PartName='/xl/workbook.xml' ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml'/><Override PartName='/xl/worksheets/sheet1.xml' ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml'/></Types>",
            "_rels/.rels": "<?xml version='1.0'?><Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'><Relationship Id='rId1' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument' Target='xl/workbook.xml'/></Relationships>",
            "xl/workbook.xml": "<?xml version='1.0'?><workbook xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main' xmlns:r='http://schemas.openxmlformats.org/officeDocument/2006/relationships'><sheets><sheet name='Sheet1' sheetId='1' r:id='rId1'/></sheets></workbook>",
            "xl/_rels/workbook.xml.rels": "<?xml version='1.0'?><Relationships xmlns='http://schemas.openxmlformats.org/package/2006/relationships'><Relationship Id='rId1' Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet' Target='worksheets/sheet1.xml'/></Relationships>",
            "xl/worksheets/sheet1.xml": f"<?xml version='1.0'?><worksheet xmlns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'><sheetData>{body}</sheetData></worksheet>"})
    else:
        raise CompleteError(f"صيغة كتابة غير مدعومة: {suf}")
    return f"تمت كتابة {path.name} ({path.stat().st_size} بايت)"


def doc_write(path: Path, content: str) -> str:
    """Write a document with compensation: the new content is built in a
    temp file beside the target, an existing target is backed up first,
    and any failure restores the backup byte-for-byte (§4.7)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    backup_path = None
    tmp_path = None
    try:
        if path.is_file() and not path.is_symlink():
            fd, name = tempfile.mkstemp(prefix=".agent-backup-",
                                        dir=str(path.parent))
            os.close(fd)
            backup_path = Path(name)
            shutil.copyfile(path, backup_path)
        fd, name = tempfile.mkstemp(prefix=".agent-doc-",
                                    suffix=path.suffix, dir=str(path.parent))
        os.close(fd)
        tmp_path = Path(name)
        _doc_write_to(tmp_path, content)
        digest = hashlib.sha256(tmp_path.read_bytes()).hexdigest()
        tmp_path.replace(path)
        tmp_path = None
        return (f"تمت كتابة {path.name} ({path.stat().st_size} بايت، "
                f"sha256={digest[:16]}…)")
    except Exception as exc:
        compensated = False
        if backup_path is not None and backup_path.exists():
            try:
                shutil.copyfile(backup_path, path)
                compensated = True
            except OSError:
                pass
        err = CompleteError(
            f"فشلت كتابة المستند {path.name}: {exc}"
            + (" — تمت استعادة النسخة السابقة (compensation)." if compensated else ""))
        err.compensated = compensated
        err.evidence = f"doc_write {path.name} compensated={compensated}"
        raise err from exc
    finally:
        for p in (tmp_path, backup_path):
            if p is not None:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass


# ---------- Restricted subprocess code execution (honest, §4.1) ----------
def restricted_run(code: str, workdir: Path, timeout: int = 20) -> str:
    """Restricted subprocess, *not* an OS sandbox (see code_exec)."""
    from .code_exec import CodeExecError, run_code
    try:
        return run_code(code, workdir, timeout=timeout)
    except CodeExecError as exc:
        raise CompleteError(str(exc)) from exc


# Legacy name kept as an alias; it was never a sandbox.
sandbox_run = restricted_run


# ---------- Deep research ----------
def deep_research(query: str, search_fn, fetch_fn, providers=None, max_sources: int = 5) -> str:
    queries = [query, query + " official documentation", query + " review comparison"]
    def _norm_url(url: str) -> str:
        # Dedupe the same source behind tracking params/fragments.
        url = url.split("#", 1)[0]
        base, _, query = url.partition("?")
        keep = [kv for kv in query.split("&") if kv and not kv.startswith(
            ("utm_", "fbclid=", "gclid="))]
        return base.rstrip("/").lower() + (("?" + "&".join(sorted(keep)))
                                           if keep else "")

    seen, sources = set(), []
    for q in queries:
        try:
            hits = search_fn(q, limit=max_sources)
        except Exception:
            continue
        for hit in hits if isinstance(hits, list) else []:
            url = hit.get("url", "") if isinstance(hit, dict) else ""
            key = _norm_url(url) if url else ""
            if url and key not in seen:
                seen.add(key)
                sources.append(hit)
        if len(sources) >= max_sources:
            break
    sources = sources[:max_sources]
    if not sources:
        return "لم أجد مصادر. جرّب صياغة أخرى أو تحقق من الاتصال."
    chunks, cites = [], []
    fetched = time.strftime("%Y-%m-%d")
    for i, s in enumerate(sources, 1):
        cites.append(f"[{i}] {s.get('title','')} — {s['url']} "
                     f"(جُلب {fetched}؛ تاريخ النشر غير متحقق منه)")
        try:
            chunks.append(f"[{i}] " + str(fetch_fn(s["url"]))[:4000])
        except Exception as exc:
            chunks.append(f"[{i}] تعذر الجلب: {exc}")
    body = "\n\n".join(chunks)
    if providers is not None:
        try:
            summary = providers.chat([
                {"role": "system", "content": "لخّص بالعربي مع إحالات [n] لكل ادعاء، واذكر التعارضات."},
                {"role": "user", "content": f"السؤال: {query}\n\nالمصادر:\n{body}"}], task="chat")
            return summary + "\n\nالمصادر:\n" + "\n".join(cites)
        except Exception:
            pass
    return "نتائج البحث (بدون تلخيص نموذج):\n" + body[:10000] + "\n\nالمصادر:\n" + "\n".join(cites)


# ---------- Commerce preparation (never pays silently) ----------
class Commerce:
    def __init__(self, db_path: Path):
        self.db = sqlite3.connect(str(db_path), check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS drafts(
          id INTEGER PRIMARY KEY, kind TEXT, title TEXT, details TEXT,
          total REAL, currency TEXT, status TEXT, created_at REAL)""")
        self.db.commit()

    def prepare(self, kind: str, title: str, details: str, total: float, currency: str = "EGP") -> str:
        cur = self.db.execute("INSERT INTO drafts(kind,title,details,total,currency,status,created_at)"
                              " VALUES(?,?,?,?,?,'prepared',?)",
                              (kind, title, details, float(total), currency, time.time()))
        self.db.commit()
        return (f"مسودة {kind} رقم {cur.lastrowid}: {title} — الإجمالي {total} {currency}. "
                "لم يتم الدفع. الدفع يحتاج موافقتك الصريحة وبطاقة لا تُحفظ هنا.")

    def list_drafts(self) -> str:
        rows = self.db.execute("SELECT id,kind,title,total,currency,status FROM drafts ORDER BY id DESC LIMIT 20").fetchall()
        return json.dumps(rows, ensure_ascii=False) if rows else "لا مسودات."


# ---------- Organization + backup/restore ----------
def organize_plan(root: Path) -> dict[str, list[str]]:
    cats = {"صور": {".png", ".jpg", ".jpeg", ".gif", ".webp"}, "مستندات": {".pdf", ".docx", ".xlsx", ".txt", ".md"},
            "صوت": {".mp3", ".wav", ".ogg"}, "فيديو": {".mp4", ".mkv"}, "أرشيف": {".zip", ".rar", ".7z"}}
    plan: dict[str, list[str]] = {}
    for p in sorted(root.iterdir()):
        if p.is_file() and not p.is_symlink():
            cat = next((c for c, exts in cats.items() if p.suffix.lower() in exts), "أخرى")
            plan.setdefault(cat, []).append(p.name)
    return plan


def organize_execute(root: Path) -> str:
    """Move files into category folders: never overwrite an existing
    destination (those files are skipped and reported), and roll back
    every completed move if a later move fails (§5.6/§4.7)."""
    root = Path(root)
    plan = organize_plan(root)
    moved: list[tuple[Path, Path]] = []
    skipped: list[str] = []
    try:
        for cat, names in plan.items():
            dest_dir = root / cat
            if dest_dir.is_symlink() or (dest_dir.exists() and not dest_dir.is_dir()):
                raise CompleteError(f"مجلد الوجهة غير صالح: {cat}")
            dest_dir.mkdir(exist_ok=True)
            for name in names:
                src, dest = root / name, dest_dir / name
                if dest.exists() or dest.is_symlink():
                    skipped.append(f"{cat}/{name}")
                    continue
                if src.is_symlink() or not src.is_file():
                    skipped.append(name)
                    continue
                shutil.move(str(src), str(dest))
                moved.append((src, dest))
    except Exception as exc:
        rollback_failures = []
        for src, dest in reversed(moved):
            try:
                if dest.exists() and not src.exists():
                    shutil.move(str(dest), str(src))
            except OSError as rb_exc:
                rollback_failures.append(f"{dest.name}: {rb_exc}")
        err = CompleteError(
            f"فشل تنظيم الملفات: {exc} — "
            + (f"تم التراجع عن {len(moved)} نقلة (rollback كامل)."
               if not rollback_failures else
               f"التراجع لم يكتمل: {'; '.join(rollback_failures)}"))
        err.compensated = not rollback_failures
        err.uncertain = bool(rollback_failures)
        err.evidence = (f"organize moved={len(moved)} "
                        f"rollback_failures={len(rollback_failures)}")
        raise err from exc
    note = (f" وتخطيت {len(skipped)} ملفاً لأن وجهته موجودة أصلاً "
            f"(لم أكتب فوق أي ملف): {', '.join(skipped[:10])}"
            if skipped else "")
    return f"تم تنظيم {len(moved)} ملفاً في {len(plan)} مجلدات.{note}"


# ---------- Backup / staged restore (§5.4) ----------
# Limits (module-level so tests/ops can tighten them).
MAX_BACKUP_FILES = 2000
MAX_BACKUP_FILE_BYTES = 512 * 1024 * 1024
MAX_BACKUP_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_BACKUP_ARCHIVE_BYTES = 1024 * 1024 * 1024
_SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
_STAGING_NAME = ".wakili-restore-staging"
_RUNTIME_LOCK_NAME = ".wakili-runtime.lock"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sqlite_online_snapshot(src: Path, dest: Path) -> None:
    """Consistent copy via the SQLite Online Backup API, so committed
    pages still living in the WAL file are included (§5.4)."""
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=15)
    try:
        target = sqlite3.connect(str(dest))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def backup(cfg, out: Path) -> str:
    """Create a verified backup archive atomically.

    Databases are snapshotted with the Online Backup API (WAL-safe),
    symlinks and ``-wal``/``-shm`` sidecars are excluded, every file is
    listed in ``manifest.json`` with SHA-256 + size, and the archive is
    built in a temp file then atomically replaced — a failed backup
    never destroys the previous one.
    """
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    data_dir = Path(cfg.data_dir)
    files: dict[str, dict] = {}
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".agent-backup-",
                                        suffix=".zip", dir=str(out.parent))
    os.close(tmp_fd)
    tmp_zip = Path(tmp_name)
    try:
        with tempfile.TemporaryDirectory(prefix="wakili-backup-") as snap_dir:
            entries: list[tuple[Path, str]] = []  # (local file, arcname)
            if data_dir.is_dir():
                for p in sorted(data_dir.rglob("*")):
                    if p.is_symlink() or not p.is_file():
                        continue
                    if p.name.endswith(("-wal", "-shm")) or \
                            p.suffix in {".wal", ".shm"}:
                        continue
                    arc = f"{data_dir.name}/{p.relative_to(data_dir).as_posix()}"
                    if p.suffix.lower() in _SQLITE_SUFFIXES:
                        snap = Path(snap_dir) / f"{len(entries)}-{p.name}"
                        _sqlite_online_snapshot(p, snap)
                        entries.append((snap, arc))
                    else:
                        entries.append((p, arc))
            cfg_file = Path(getattr(cfg, "config_path", "config.toml"))
            if cfg_file.is_file() and not cfg_file.is_symlink():
                entries.append((cfg_file, "config.toml"))
            if len(entries) > MAX_BACKUP_FILES:
                raise CompleteError(
                    f"عدد ملفات النسخة ({len(entries)}) أكبر من الحد "
                    f"({MAX_BACKUP_FILES}).")
            total = 0
            with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as z:
                for local, arc in entries:
                    size = local.stat().st_size
                    if size > MAX_BACKUP_FILE_BYTES:
                        raise CompleteError(f"ملف أكبر من حد النسخ: {arc}")
                    total += size
                    if total > MAX_BACKUP_TOTAL_BYTES:
                        raise CompleteError("الحجم الكلي للنسخة أكبر من الحد.")
                    files[arc] = {"sha256": _sha256_file(local), "size": size}
                    z.write(local, arc)
                manifest = {"version": 2, "created_at": time.time(),
                            "data_dir_name": data_dir.name, "files": files}
                z.writestr("manifest.json",
                           json.dumps(manifest, ensure_ascii=False, indent=1))
        os.replace(tmp_zip, out)  # atomic; old backup survives any failure
    except BaseException:
        tmp_zip.unlink(missing_ok=True)
        raise
    return (f"نسخة احتياطية: {out.name} ({len(files)} ملفاً، "
            f"{out.stat().st_size} بايت، manifest SHA-256)")


def _validate_arcname(name: str) -> None:
    if (not name or name.startswith(("/", "\\")) or "\\" in name
            or re.match(r"^[A-Za-z]:", name)
            or any(part in {"", ".", ".."} for part in name.split("/"))):
        raise CompleteError(f"مسار أرشيف غير آمن — رفض الاستعادة: {name!r}")


def _read_manifest(z: zipfile.ZipFile) -> dict[str, dict]:
    """Parse + normalise manifest (v2 dict or legacy name->sha256)."""
    try:
        raw = json.loads(z.read("manifest.json").decode("utf-8"))
    except Exception as exc:
        raise CompleteError(f"manifest غير صالح — رفض الاستعادة: {exc}") from exc
    files = raw.get("files") if isinstance(raw, dict) else None
    if files is None and isinstance(raw, dict):
        files = raw  # legacy v1: {name: sha256}
    if not isinstance(files, dict) or not files:
        raise CompleteError("manifest فارغ أو غير صالح — رفض الاستعادة.")
    out: dict[str, dict] = {}
    for name, meta in files.items():
        _validate_arcname(str(name))
        if isinstance(meta, str):
            meta = {"sha256": meta}
        if not isinstance(meta, dict) or not re.fullmatch(
                r"[0-9a-f]{64}", str(meta.get("sha256", ""))):
            raise CompleteError(f"manifest بلا SHA-256 صالح لـ {name}")
        size = meta.get("size")
        out[str(name)] = {"sha256": str(meta["sha256"]),
                          "size": int(size) if size is not None else None}
    return out


def _verify_archive(archive: Path) -> dict[str, dict]:
    """Full archive validation before anything is staged: duplicates,
    traversal, symlinks, oversize, extra/missing files, SHA-256 (§5.4)."""
    archive = Path(archive)
    if not archive.is_file():
        raise CompleteError(f"أرشيف غير موجود: {archive}")
    if archive.stat().st_size > MAX_BACKUP_ARCHIVE_BYTES:
        raise CompleteError("حجم الأرشيف أكبر من الحد — رفض الاستعادة.")
    try:
        z = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise CompleteError(f"أرشيف ZIP غير صالح: {exc}") from exc
    with z:
        infos = z.infolist()
        names = [i.filename for i in infos]
        if len(names) != len(set(names)):
            raise CompleteError("أسماء مكررة في الأرشيف — رفض الاستعادة.")
        if "manifest.json" not in names:
            raise CompleteError("أرشيف بلا manifest — رفض الاستعادة.")
        if len(infos) > MAX_BACKUP_FILES + 1:
            raise CompleteError("عدد ملفات الأرشيف أكبر من الحد — رفض الاستعادة.")
        manifest = _read_manifest(z)
        total = 0
        for info in infos:
            name = info.filename
            if name.endswith("/"):
                continue
            _validate_arcname(name)
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise CompleteError(f"رابط رمزي في الأرشيف — رفض الاستعادة: {name}")
            if name == "manifest.json":
                continue
            if name not in manifest:
                raise CompleteError(f"ملف زائد غير موجود في manifest: {name}")
            if name.endswith(("-wal", "-shm")):
                raise CompleteError(f"ملف WAL/SHM في الأرشيف — رفض: {name}")
            top = name.split("/", 1)[0]
            if name != "config.toml" and "/" not in name:
                raise CompleteError(f"ملف خارج مجلد البيانات في الأرشيف: {name}")
            if info.file_size > MAX_BACKUP_FILE_BYTES:
                raise CompleteError(f"ملف أكبر من الحد في الأرشيف: {name}")
            total += info.file_size
            if total > MAX_BACKUP_TOTAL_BYTES:
                raise CompleteError("الحجم الكلي للأرشيف أكبر من الحد — رفض.")
            expected_size = manifest[name]["size"]
            if expected_size is not None and expected_size != info.file_size:
                raise CompleteError(f"حجم غير مطابق للـmanifest: {name}")
            digest = hashlib.sha256()
            with z.open(info) as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != manifest[name]["sha256"]:
                raise CompleteError(f"هاش SHA-256 غير مطابق (عبث/تلف): {name}")
        missing = set(manifest) - set(names)
        if missing:
            raise CompleteError(
                f"ملفات في manifest غير موجودة في الأرشيف: {sorted(missing)}")
    return manifest


def staging_dir(cfg) -> Path:
    return Path(cfg.data_dir).parent / _STAGING_NAME


def runtime_lock_path(cfg) -> Path:
    """Shared OS lock file: a running server should hold this lock for
    its lifetime; staged restore application refuses while it is held."""
    return Path(cfg.data_dir).parent / _RUNTIME_LOCK_NAME


def restore(cfg, archive: Path) -> str:
    """Stage a restore; never touch live databases (§5.4).

    The archive is fully verified, extracted to a staging directory
    beside the data dir, and re-verified there. It is applied only by
    :func:`apply_staged_restore` after the server is stopped.
    """
    archive = Path(archive)
    manifest = _verify_archive(archive)
    data_dir = Path(cfg.data_dir)
    stage = staging_dir(cfg)
    stage.parent.mkdir(parents=True, exist_ok=True)
    tmp_stage = Path(tempfile.mkdtemp(prefix=".wakili-staging-",
                                      dir=str(stage.parent)))
    try:
        (tmp_stage / "data").mkdir(parents=True, exist_ok=True)
        staged_files: dict[str, dict] = {}
        with zipfile.ZipFile(archive) as z:
            for name, meta in sorted(manifest.items()):
                if name == "config.toml":
                    rel = Path("config.toml")
                else:
                    # Strip the original data-dir name; stage under data/.
                    rel = Path("data") / Path(*name.split("/")[1:])
                target = tmp_stage / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                written = 0
                with z.open(name) as src, open(target, "wb") as dst:
                    for chunk in iter(lambda: src.read(1024 * 1024), b""):
                        written += len(chunk)
                        if written > MAX_BACKUP_FILE_BYTES:
                            raise CompleteError(f"ملف أكبر من الحد: {name}")
                        digest.update(chunk)
                        dst.write(chunk)
                if digest.hexdigest() != meta["sha256"]:
                    raise CompleteError(f"هاش غير مطابق بعد الاستخراج: {name}")
                staged_files[rel.as_posix()] = {
                    "sha256": meta["sha256"], "size": written}
        marker = {"version": 2, "staged_at": time.time(),
                  "source_archive": archive.name,
                  "target_data_dir": str(data_dir),
                  "config_path": str(getattr(cfg, "config_path", "config.toml")),
                  "files": staged_files}
        (tmp_stage / "staging.json").write_text(
            json.dumps(marker, ensure_ascii=False, indent=1), encoding="utf-8")
        # Atomic-ish staging swap: keep the previous staging until the
        # new one is fully verified, then replace it.
        old_stage = None
        if stage.exists():
            old_stage = Path(tempfile.mkdtemp(prefix=".wakili-old-staging-",
                                              dir=str(stage.parent)))
            old_stage.rmdir()
            os.replace(stage, old_stage)
        try:
            os.replace(tmp_stage, stage)
        except BaseException:
            if old_stage is not None and old_stage.exists() \
                    and not stage.exists():
                os.replace(old_stage, stage)
            raise
        if old_stage is not None:
            shutil.rmtree(old_stage, ignore_errors=True)
    except BaseException:
        shutil.rmtree(tmp_stage, ignore_errors=True)
        raise
    return (f"تم تجهيز الاستعادة والتحقق من {len(manifest)} ملفاً (SHA-256) "
            f"في staging: {stage.name}. لم تُلمس قواعد البيانات الحالية؛ "
            "الاستعادة تُطبق فقط بعد إيقاف الخادم "
            "(apply_staged_restore عند بدء التشغيل التالي).")


class _RuntimeLock:
    """Non-blocking exclusive OS lock on the shared runtime lock file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fh.fileno(),
                            fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._fh.close()
            self._fh = None
            return False
        return True

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self._fh.close()
        self._fh = None


def apply_staged_restore(cfg, server_stopped: bool = False) -> str:
    """Apply a staged restore — only with the server stopped (§5.4).

    Requires the caller to assert ``server_stopped=True`` (startup path,
    before opening databases) *and* acquires the shared runtime OS lock,
    refusing if another process holds it. Staging is re-verified
    (count/size/SHA-256) before anything moves; the current data dir is
    kept as a timestamped rollback copy, and a mid-apply failure puts
    it back.
    """
    if not server_stopped:
        raise CompleteError(
            "رفض تطبيق الاستعادة والخادم قد يكون شغالاً: أوقف الخادم "
            "ثم طبّق الاستعادة المرحلية عند بدء التشغيل.")
    stage = staging_dir(cfg)
    marker_path = stage / "staging.json"
    if not marker_path.is_file():
        return "لا استعادة مرحلية منتظرة."
    lock = _RuntimeLock(runtime_lock_path(cfg))
    if not lock.acquire():
        raise CompleteError(
            "رفض تطبيق الاستعادة: عملية أخرى ممسكة بقفل التشغيل "
            f"({runtime_lock_path(cfg).name}) — الخادم غالباً شغال.")
    try:
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
            files = marker["files"]
        except Exception as exc:
            raise CompleteError(f"بيانات staging غير صالحة: {exc}") from exc
        if not isinstance(files, dict) or len(files) > MAX_BACKUP_FILES:
            raise CompleteError("عدد ملفات staging غير صالح — رفض التطبيق.")
        total = 0
        for rel, meta in files.items():
            _validate_arcname(str(rel))
            if rel != "config.toml" and not str(rel).startswith("data/"):
                raise CompleteError(f"مسار staging غير متوقع: {rel}")
            target = stage / rel
            if target.is_symlink() or not target.is_file():
                raise CompleteError(f"ملف staging مفقود/رابط رمزي: {rel}")
            size = target.stat().st_size
            if size > MAX_BACKUP_FILE_BYTES or size != meta.get("size"):
                raise CompleteError(f"حجم staging غير مطابق: {rel}")
            total += size
            if total > MAX_BACKUP_TOTAL_BYTES:
                raise CompleteError("حجم staging الكلي أكبر من الحد.")
            if _sha256_file(target) != meta.get("sha256"):
                raise CompleteError(f"هاش staging غير مطابق (عبث): {rel}")
        data_dir = Path(cfg.data_dir)
        parent = data_dir.parent
        parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        rollback = parent / f".wakili-rollback-{stamp}"
        suffix = 0
        while rollback.exists():
            suffix += 1
            rollback = parent / f".wakili-rollback-{stamp}-{suffix}"
        rollback.mkdir(parents=True)
        moved_old = moved_new = config_replaced = False
        config_target = Path(marker.get("config_path")
                             or getattr(cfg, "config_path", "config.toml"))
        staged_config = stage / "config.toml"
        try:
            if data_dir.exists():
                os.replace(data_dir, rollback / "data")
                moved_old = True
            os.replace(stage / "data", data_dir)
            moved_new = True
            if staged_config.is_file():
                if config_target.is_file():
                    shutil.copyfile(config_target,
                                    rollback / "config.toml.bak")
                tmp_cfg = config_target.with_suffix(
                    config_target.suffix + ".restore-tmp")
                shutil.copyfile(staged_config, tmp_cfg)
                os.replace(tmp_cfg, config_target)
                config_replaced = True
        except BaseException as exc:
            # Roll back to the pre-restore state as far as possible.
            try:
                if moved_new and data_dir.exists():
                    shutil.rmtree(data_dir, ignore_errors=True)
                if moved_old and (rollback / "data").exists() \
                        and not data_dir.exists():
                    os.replace(rollback / "data", data_dir)
                bak = rollback / "config.toml.bak"
                if config_replaced and bak.is_file():
                    shutil.copyfile(bak, config_target)
            except OSError:
                pass
            raise CompleteError(
                f"فشل تطبيق الاستعادة وتم التراجع للنسخة السابقة: {exc}"
            ) from exc
        shutil.rmtree(stage, ignore_errors=True)
        return (f"تم تطبيق الاستعادة المرحلية ({len(files)} ملفاً). "
                f"نسخة الرجوع محفوظة في: {rollback}")
    finally:
        lock.release()


# ---------- Health ----------
def health(cfg, memory) -> str:
    checks = {}
    try:
        memory.db.execute("PRAGMA integrity_check").fetchone()
        checks["memory_db"] = "ok"
    except Exception as exc:
        checks["memory_db"] = str(exc)
    usage = shutil.disk_usage(str(Path(cfg.data_dir).parent if Path(cfg.data_dir).exists() else "."))
    checks["disk_free_gb"] = round(usage.free / 1e9, 1)
    checks["python"] = platform.python_version()
    checks["os"] = platform.system()
    checks["tts"] = tts_status(cfg)
    checks["browser"] = "playwright" if shutil.which("playwright") else "optional-not-installed"
    checks["code_execution"] = bool(getattr(cfg, "allow_code_execution", False))
    checks["code_execution_isolation"] = (
        "restricted subprocess only — not an OS sandbox")
    return json.dumps(checks, ensure_ascii=False, indent=1)


# ---------- MCP plugin registry (stdio JSON-RPC, §4.6/§5.5) ----------
# Registering an MCP server means running an external program: approval
# is required at the tool layer, shell interpreters/metacharacters are
# rejected, the child gets a secret-free environment, output is capped
# while reading, and timeout kills the whole process group. None of
# this makes the server trusted code or an OS sandbox.
MCP_MAX_OUTPUT_BYTES = 256 * 1024
MCP_MAX_PARAMS_BYTES = 64 * 1024
_MCP_SHELL_PROGRAMS = {"sh", "bash", "zsh", "cmd", "cmd.exe", "powershell",
                       "powershell.exe", "pwsh", "pwsh.exe"}


def _validate_mcp_argv(command) -> list[str]:
    if isinstance(command, (list, tuple)):
        argv = [str(a) for a in command]
    elif isinstance(command, str):
        if not command.strip() or len(command) > 2000:
            raise CompleteError("أمر خادم MCP فارغ أو أطول من الحد.")
        if any(tok in command for tok in (";", "|", "&", ">", "<", "`",
                                          "$(", "\n", "\r")):
            raise CompleteError(
                "أمر MCP لازم يكون برنامجاً واحداً بوسائطه، "
                "من غير معاملات شِل أو سلاسل أوامر.")
        try:
            argv = shlex.split(command, posix=(os.name != "nt"))
        except ValueError as exc:
            raise CompleteError(f"صياغة أمر MCP غير صحيحة: {exc}") from exc
    else:
        raise CompleteError("أمر خادم MCP غير صالح.")
    if not argv or len(argv) > 32 or any(len(a) > 1000 for a in argv):
        raise CompleteError("أمر خادم MCP غير صالح أو وسائطه كتيرة.")
    prog = Path(argv[0]).name.lower()
    if prog in _MCP_SHELL_PROGRAMS:
        raise CompleteError(
            "تشغيل خادم MCP عبر مفسّر شِل غير مسموح؛ سجّل البرنامج مباشرة.")
    return argv


class McpRegistry:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.servers: dict = {}
        # ملف السجل لو باظ، الخوادم مش «مش موجودة» — السجل نفسه مش مقروء.
        # الفرق مهم: قبل كده كانت القايمة تطلع فاضية في سكوت.
        self.load_error: str = ""
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as exc:
                self.servers = {}
                self.load_error = f"{type(exc).__name__}: {exc}"
            else:
                if isinstance(loaded, dict):
                    self.servers = loaded
                else:
                    self.servers = {}
                    self.load_error = ("الملف مش قاموس أسماء وخوادم "
                                       f"({type(loaded).__name__})")

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.servers, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    def register(self, name: str, command: str) -> str:
        if not re.fullmatch(r"[\w\-]{1,40}", name):
            raise CompleteError("اسم خادم MCP غير صالح.")
        argv = _validate_mcp_argv(command)
        self.servers[name] = {"command": command, "argv": argv}
        self._save()
        return f"سُجّل خادم MCP: {name}"

    def list(self) -> str:
        if self.load_error:
            return (f"سجل خوادم MCP مش مقروء ({self.load_error}) — "
                    f"الملف: {self.path}. مش بقول إن مفيش خوادم؛ "
                    "الملف نفسه تالف، وصلّحه أو امسحه وسجّل الخوادم من جديد.")
        return json.dumps(self.servers, ensure_ascii=False) if self.servers else "لا خوادم MCP مسجلة."

    def list_tools(self, name: str) -> str:
        return self.call(name, "tools/list", "{}")

    def call_tool(self, name: str, tool: str, arguments: dict | None = None) -> str:
        return self.call(name, "tools/call",
                         json.dumps({"name": tool, "arguments": arguments or {}},
                                    ensure_ascii=False))

    def call(self, name: str, method: str, params_json: str = "{}",
             timeout: float = 30) -> str:
        if name not in self.servers:
            raise CompleteError("خادم MCP غير مسجل.")
        if not re.fullmatch(r"[A-Za-z][\w./-]{0,80}", str(method)):
            raise CompleteError("طريقة MCP غير صالحة.")
        if len(str(params_json)) > MCP_MAX_PARAMS_BYTES:
            raise CompleteError("معاملات MCP أكبر من الحد المسموح.")
        try:
            params = json.loads(params_json or "{}")
        except json.JSONDecodeError as exc:
            raise CompleteError(f"معاملات MCP ليست JSON صالحاً: {exc}") from exc
        if not isinstance(params, dict):
            raise CompleteError("معاملات MCP لازم تكون كائن JSON.")
        entry = self.servers[name]
        argv = _validate_mcp_argv(entry.get("argv") or entry.get("command", ""))
        timeout = max(1.0, min(float(timeout), 120.0))
        from .redact import clean_env
        kwargs: dict = {}
        if os.name == "posix":
            kwargs["start_new_session"] = True
        elif os.name == "nt":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE,
                                    env=clean_env(), **kwargs)
        except OSError as exc:
            raise CompleteError(f"تعذر تشغيل خادم MCP: {exc}") from exc
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                        "clientInfo": {"name": "amr-agent", "version": "1.0.7"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": method, "params": params}]
        out_sink: list = []
        err_sink: list = []

        overflow = {"stdout": False}
        read_errors: list = []

        def _reader(stream, sink, track_overflow=False):
            kept = bytearray()
            try:
                while True:
                    chunk = stream.read(8192)
                    if not chunk:
                        break
                    if len(kept) < MCP_MAX_OUTPUT_BYTES:
                        kept += chunk[:MCP_MAX_OUTPUT_BYTES - len(kept)]
                    if track_overflow and len(kept) >= MCP_MAX_OUTPUT_BYTES:
                        overflow["stdout"] = True
            except Exception as exc:
                # قراءة المخرَج فشلت: أي رد ناقص مش دليل على إن النداء فشل،
                # ولا على إنه نجح. بنسجّل السبب بدل ما نبلعه.
                read_errors.append(f"{type(exc).__name__}: {exc}")
            sink.append(bytes(kept))

        readers = [threading.Thread(target=_reader,
                                    args=(proc.stdout, out_sink, True),
                                    daemon=True),
                   threading.Thread(target=_reader, args=(proc.stderr, err_sink),
                                    daemon=True)]
        for reader in readers:
            reader.start()
        try:
            proc.stdin.write(
                ("\n".join(json.dumps(r) for r in reqs) + "\n").encode())
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            for reader in readers:
                reader.join(timeout=2)
            for stream in (proc.stdout, proc.stderr):
                try:
                    stream.close()
                except Exception:
                    pass
            err = CompleteError(
                "انتهت مهلة خادم MCP وتم إيقاف مجموعة عملياته. "
                "نتيجة الطلب غير مؤكدة؛ لن أعيده تلقائياً.")
            err.uncertain = True
            err.evidence = f"mcp {name} {method} timeout={timeout}s"
            raise err
        for reader in readers:
            reader.join(timeout=2)
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except Exception:
                pass
        out = (out_sink[0] if out_sink else b"").decode("utf-8", "replace")
        if read_errors and not out.strip():
            err = CompleteError(
                "قراءة رد خادم MCP اتقطعت (" + read_errors[0][:200] + ") — "
                "مفيش رد كامل، فمش هعتبر الطلب ناجح. نتيجة الطلب غير مؤكدة "
                "ولن أعيده تلقائياً.")
            err.uncertain = True
            err.evidence = f"mcp {name} {method} read_error={read_errors[0][:200]}"
            raise err
        if overflow["stdout"]:
            err = CompleteError(
                f"مخرجات خادم MCP أكبر من الحد ({MCP_MAX_OUTPUT_BYTES} بايت) "
                "وتم رفضها؛ نتيجة الطلب غير مؤكدة ولن أعيده تلقائياً.")
            err.uncertain = True
            err.evidence = f"mcp {name} {method} output cap exceeded"
            raise err
        for line in out.splitlines():
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if isinstance(msg, dict) and msg.get("id") == 2:
                return json.dumps(msg.get("result", msg.get("error")),
                                  ensure_ascii=False)[:12000]
        err_text = (err_sink[0] if err_sink else b"").decode(
            "utf-8", "replace")[:300]
        raise CompleteError("لا رد من خادم MCP: " + (out[:300] or err_text))

    @staticmethod
    def _kill_tree(proc: subprocess.Popen) -> None:
        try:
            if os.name == "posix":
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                return
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=10)
                return
        except Exception:
            pass
        try:
            proc.kill()
        except Exception:
            pass
