"""تطوير النفس: مسموح محدود، ونسخة معزولة، وتقييم قبل/بعد، وموافقة بشرية، وسجل واحد.

الحد (من تصميم العقل، البند ٤): التطبيق يقدر يضيف مهارة، يغيّر تفضيلًا،
يضيف سيرفر أدوات، يغيّر موديل. وممنوع عليه: الكود، والتبعيات، والصلاحيات،
والمفاتيح، ودرجة الخصوصية الافتراضية، ومحرّكه نفسه.

الحكم على التغيير مش رأي الموديل في نفسه: تقييم قبل وتقييم بعد، والرقم هو
اللي بيقرر.

ثلاث قواعد بتحكم الملف ده (v1.0.16):

1. **التجربة على نسخة، مش على الحي.** أي تغيير في المهارات أو الإعداد بيتحسب
   الفرق بتاعه أولًا، وبيتطبّق على نسخة كاملة من الحي، وبيتقيّم عليها. الحي
   ما بيتلمسش غير في الترقية، وبعد ما التقييم يقول إن النسخة أحسن أو مساوية.
2. **مفيش ترقية من غير موافقة بشرية.** البوابة في مكان واحد: `_gate`.
   الاقتراح (propose) بيسجّل وبيعرض الفرق، والتطبيق (apply) بيمشي بس لو فيه
   موافقة اتخذها إنسان في `ActionLog.decide` (نفس بوابة «وافق/ارفض» في الشات
   والتطبيق). الجهة اللي بتقترح ما تقدرش توافق على نفسها: مفيش دالة هنا
   بتوافق، والمفاتيح كلها بتقفل لو مفيش موافقة مسجّلة.
3. **كل محاولة بتتسجّل.** الاقتراح، والفرق، والتقييم قبل وبعد، والحكم، والنسخة
   اللي اتجربت عليها، والدليل من القرص بعد الترقية، والرجوع لو حصل.

نقطة الدخول الواحدة للأداة والـendpoint وأمر `python -m agent selfdev` هي
`run()`؛ كلهم بيدخلوا منها، فمفيش مسار تاني بيوصل للتطبيق.
"""

from __future__ import annotations

import difflib
import hashlib
import inspect
import json
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path

#: الأنواع المسموح بها. أي نوع بره القائمة = رفض مسجّل.
ALLOWED: dict[str, str] = {
    "skill_add": "إضافة مهارة (ملف في مجلد المهارات)",
    "skill_edit": "تعديل مهارة موجودة",
    "pref_set": "تغيير تفضيل",
    "mcp_add": "إضافة سيرفر أدوات",
    "model_set": "تغيير الموديل الأساسي",
}

#: ما لا يُلمس أبدًا — موجود كقائمة صريحة كي يُرفض بالاسم، لا بالنسيان.
FORBIDDEN: dict[str, str] = {
    "code_edit": "تعديل كود البرنامج",
    "dep_install": "تثبيت أو تغيير تبعية",
    "permission_widen": "توسيع صلاحية",
    "key_change": "تغيير مفتاح أو قراءته",
    "privacy_default": "تغيير درجة الخصوصية الافتراضية",
    "engine_change": "لمس المحرك",
}

#: تعديل كود البرنامج نفسه — مسموح **بس** لما المفتاح يتفتح، وبيتطبّق على
#: النسخة زي المهارات: نسخة معزولة، اختبار، تقييم، ترقية ذرّية، رجوع.
CODE_EDIT_KIND = "code_edit"

#: ملفات ما تتعدلش أبداً، حتى والمفتاح مفتوح: بوابة الموافقة نفسها، والسياسة،
#: والأمان، والمصادقة، والتنقيح، وملف الإعدادات اللي فيه المفتاح ده.
CODE_EDIT_PROTECTED = (
    "agent/selfdev.py",
    "agent/policy.py",
    "agent/security.py",
    "agent/auth.py",
    "agent/actions.py",
    "agent/redact.py",
    "agent/config.py",
)

#: من فين يقدر يعدّل: كود الوكيل والمهارات بس. الاختبارات والبناء مستثناة،
#: وإلا التغيير يقدر يضعّف البوابة اللي بتقيسه.
CODE_EDIT_ROOTS = ("agent/", "skills/")

#: الأنواع اللي بتعيش في مجلد المهارات و config.toml — دي اللي بتتجرب على
#: نسخة معزولة وتترقّى بعد التقييم.
STAGED = frozenset({"skill_add", "skill_edit", "model_set", CODE_EDIT_KIND})

#: الأنواع اللي بتعيش بره النسخة (الذاكرة وسجل أدوات MCP)، فبتتطبّق في محلها
#: ومحفوظة بنسخة ورجوع تلقائي زي الأول. مكتوب في السجل إنها in_place.
IN_PLACE = frozenset({"pref_set", "mcp_add"})

#: الأدوات اللي بتوصل للملف ده؛ المفاتيح بتتفرّق بيها عشان موافقة تطبيق ما
#: تتستعملش كموافقة رجوع.
APPLY_TOOL = "selfdev_apply"
UNDO_TOOL = "selfdev_undo"

SCHEMA = """
CREATE TABLE IF NOT EXISTS self_changes(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
  status TEXT NOT NULL, before_score INTEGER, after_score INTEGER,
  before_total INTEGER, after_total INTEGER, note TEXT NOT NULL DEFAULT '',
  snapshot TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, decided_at REAL);
"""


class SelfDevError(RuntimeError):
    """فشل في خطوة من خطوات التطبيق؛ بيتسجّل ويترجع منه."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _accepts_root(fn) -> bool:
    """التقييم بياخد مسار النسخة لو بيقبل وسيطًا؛ غير كده بيتنادى زي الأول."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
               for p in params)


class SelfDev:
    def __init__(self, agent, evaluator=None) -> None:
        self.agent = agent
        self.cfg = agent.cfg
        # جذر الكود اللي التعديل الذاتي بيتحسب عليه (مجلد التطبيق).
        self.code_root = Path(self.cfg.package_root())
        self._lock = threading.RLock()
        base = Path(self.cfg.data_dir)
        base.mkdir(parents=True, exist_ok=True)
        self.dir = base / "selfdev"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(base / "selfdev.db"),
                                  check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()
        self._migrate()
        #: تقييم مُتحكَّم فيه في الاختبارات؛ لو None بنستخدم تقييم الوكيل
        #: المقاس على النسخة المعزولة.
        self._evaluator = evaluator

    # -- التقييم ---------------------------------------------------
    def _default_eval(self, root=None) -> dict:
        from .evals import run_evals
        if root is None:
            return run_evals()
        root = Path(root)
        cfgp = root / "config.toml"
        return run_evals(skills_dir=root / "skills",
                         config_path=cfgp if cfgp.exists() else None)

    def evaluate(self, root=None) -> dict:
        """تقييم الوكيل، ولو اتمرّر مسار بيتم التقييم على النسخة دي."""
        ev = self._evaluator or self._default_eval
        try:
            rep = ev(Path(root)) if _accepts_root(ev) else ev()
        except Exception as exc:  # تقييم وقع = مش دليل نجاح
            return {"score": -1, "total": 0, "error": f"{type(exc).__name__}: {exc}"}
        return {"score": int(rep.get("score", 0)), "total": int(rep.get("total", 0)),
                "percent": rep.get("percent")}

    # -- الاقتراح ---------------------------------------------------
    def code_edit_enabled(self) -> bool:
        """تعديل الكود مقفول افتراضيًا: المفتاح في config.toml أو البيئة."""
        import os as _os
        if _os.environ.get("AGENT_SELFDEV_CODE_EDIT", "").strip() in ("1", "true", "yes"):
            return True
        return bool(getattr(self.cfg, "selfdev_code_edit", False))

    def propose(self, kind: str, payload: dict | str) -> dict:
        """يسجّل اقتراحًا. الأنواع الممنوعة بتترفض **وتتسجل**، مش بتتبخر."""
        cid = uuid.uuid4().hex[:12]
        now = time.time()
        body = json.dumps(payload, ensure_ascii=False) if isinstance(payload, dict) \
            else str(payload)
        if kind in FORBIDDEN and not (kind == CODE_EDIT_KIND and self.code_edit_enabled()):
            self._row(cid, kind, body, "refused", note=FORBIDDEN[kind], now=now)
            return {"ok": False, "id": cid, "code": "forbidden",
                    "reason": FORBIDDEN[kind]}
        if kind not in ALLOWED and kind != CODE_EDIT_KIND:
            self._row(cid, kind, body, "refused", note="نوع غير معروف", now=now)
            return {"ok": False, "id": cid, "code": "not_allowed",
                    "reason": "النوع ده مش في قائمة المسموح"}
        if kind == CODE_EDIT_KIND:
            # المسار بيتفحص وقت الاقتراح كمان، مش وقت التطبيق بس: اقتراح
            # مستحيل التطبيق ما يتسجلش "مقترح" ويقعد يستنى موافقة على لا شيء.
            try:
                self._code_edit_target(payload if isinstance(payload, dict) else {})
            except ValueError as exc:
                self._row(cid, kind, body, "refused", note=str(exc), now=now)
                return {"ok": False, "id": cid, "code": "bad_path",
                        "reason": str(exc)}
        try:
            diff = self.preview(kind, payload)
        except Exception as exc:  # عرض الفرق مش شرط للتسجيل
            diff = f"(مش قادر أحسب الفرق: {type(exc).__name__}: {exc})"
        # model_set مستثنى: الكتابة نفسها هي الدليل (وبيتحفظ .bak منها) حتى لو
        # القيمة هي هي — ده قرار F5 مش تكرار.
        if kind not in IN_PLACE and kind != "model_set" \
                and "(مفيش تغيير" in diff:
            # اقتراح مش بيغيّر حاجة = ضوضاء، ومش هيتعرض للموافقة.
            self._row(cid, kind, body, "refused",
                      note="الاقتراح مش بيغيّر أي حاجة — مفيش فرق.", now=now,
                      diff=diff)
            return {"ok": False, "id": cid, "code": "no_change",
                    "reason": "الاقتراح مش بيغيّر أي حاجة — مفيش فرق."}
        self._row(cid, kind, body, "proposed", diff=diff, now=now)
        return {"ok": True, "id": cid, "code": "proposed", "kind": kind,
                "status": "proposed", "diff": diff}

    def _row(self, cid: str, kind: str, payload: str, status: str,
             note: str = "", now: float | None = None,
             before: int | None = None, after: int | None = None,
             before_total: int | None = None, after_total: int | None = None,
             snapshot: str = "", diff: str = "", evidence: str = "",
             approval_id: int | None = None, stage: str = "") -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO self_changes(id,kind,payload,status,before_score,"
                "after_score,before_total,after_total,note,snapshot,created_at,"
                "decided_at,diff,evidence,approval_id,stage)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, kind, payload, status, before, after, before_total,
                 after_total, note, snapshot, now or time.time(), None,
                 diff, evidence, approval_id, stage))
            self.db.commit()

    def _migrate(self) -> None:
        """أعمدة v1.0.16: الفرق والدليل والموافقة والنسخة اللي اتجربت عليها.

        الصفوف القديمة بتفضل مقروءة؛ القيم الافتراضية بتقول «مش معروف».
        """
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(self_changes)")}
        for name, ddl in (
                ("diff", "ALTER TABLE self_changes ADD COLUMN diff TEXT NOT NULL DEFAULT ''"),
                ("evidence", "ALTER TABLE self_changes ADD COLUMN evidence TEXT NOT NULL DEFAULT ''"),
                ("approval_id", "ALTER TABLE self_changes ADD COLUMN approval_id INTEGER"),
                ("stage", "ALTER TABLE self_changes ADD COLUMN stage TEXT NOT NULL DEFAULT ''")):
            if name not in cols:
                self.db.execute(ddl)
        self.db.commit()

    # -- عرض الفرق -------------------------------------------------
    def preview(self, kind: str, payload) -> str:
        """الفرق بالحرف، من غير ما نلمس الحي. ده اللي بيتعرض قبل الموافقة."""
        data = payload if isinstance(payload, dict) else {}
        if kind in ("skill_add", "skill_edit"):
            name = str(data.get("name", "")).strip()
            if not name:
                raise ValueError("المهارة بلا اسم")
            if not name.endswith(".md"):
                name += ".md"
            name = Path(name).name
            target = self._skills_dir() / name
            old = target.read_text(encoding="utf-8", errors="replace").splitlines() \
                if target.is_file() else []
            new = str(data.get("body", "")).splitlines()
            return self._unified(old, new, f"skills/{name}") or f"(مفيش تغيير في skills/{name})"
        if kind == CODE_EDIT_KIND:
            target, _ = self._code_edit_target(data)
            old = target.read_text(encoding="utf-8", errors="replace").splitlines() \
                if target.is_file() else []
            new = str(data.get("body", "")).splitlines()
            rel = str(target.relative_to(self.code_root)) \
                if target.is_relative_to(self.code_root) else target.name
            return self._unified(old, new, rel) or f"(مفيش تغيير في {rel})"
        if kind == "model_set":
            provider = str(data.get("provider", "")).strip()
            if not provider:
                raise ValueError("الموديل بلا اسم مزود")
            cfgp = self._config_path()
            old = cfgp.read_text(encoding="utf-8").splitlines() if cfgp.exists() else []
            new = self._route_text("\n".join(old), provider).splitlines()
            return self._unified(old, new, "config.toml") or "(مفيش تغيير في config.toml)"
        if kind == "pref_set":
            key = str(data.get("key", "")).strip()
            if not key:
                raise ValueError("التفضيل بلا مفتاح")
            old = str(self._get_pref(key))
            return (f"--- a/prefs\n+++ b/prefs\n-{key}: {old}\n"
                    f"+{key}: {data.get('value', '')}")
        if kind == "mcp_add":
            name = str(data.get("name", "")).strip()
            command = str(data.get("command", "")).strip()
            if not name or not command:
                raise ValueError("سيرفر الأدوات محتاج اسم وأمر")
            return f"--- a/mcp.json\n+++ b/mcp.json\n+{name}: {command}"
        return ""

    @staticmethod
    def _unified(old: list[str], new: list[str], path: str) -> str:
        text = "\n".join(difflib.unified_diff(
            old, new, fromfile=f"a/{path}", tofile=f"b/{path}",
            lineterm="", n=3))
        return text[:4000]

    def _get_pref(self, key: str) -> str:
        try:
            return str(self.agent.memory.get_pref(key, "") or "")
        except Exception:
            return ""

    # -- النسخ والرجوع ----------------------------------------------
    def _skills_dir(self) -> Path:
        """مسار مطلق: مسار نسبي بيتحلّ من مجلد التشغيل، وعلى ويندوز ده
        بيختلف حسب الاختصار اللي فتح البرنامج — وده كان بيخلي النسخة فاضية."""
        p = Path(getattr(self.cfg, "skills_dir", "skills"))
        return p if p.is_absolute() else (Path(self.cfg.data_dir).parent / p)

    def _config_path(self) -> Path:
        p = Path(getattr(self.cfg, "config_path", "config.toml"))
        return p if p.is_absolute() else (Path(self.cfg.data_dir).parent / p)

    def _live_path(self, rel: Path) -> Path | None:
        """مسار النسخة → مساره في الحي. أي حاجة تانية مش بتترقّى."""
        parts = rel.parts
        if parts[:1] == ("skills",):
            return self._skills_dir().joinpath(*parts[1:])
        if parts == ("config.toml",):
            return self._config_path()
        key = "/".join(parts)
        if self.code_edit_enabled() and key not in CODE_EDIT_PROTECTED \
                and any(key.startswith(prefix) for prefix in CODE_EDIT_ROOTS):
            return self.code_root.joinpath(*parts)
        return None

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        """كتابة ذرّية: ملف مؤقت + إحلال. انقطاع في النص ما بيسيبش ملف نصّه ملف.

        ونسخة `.bak` بتتحفظ قبل الإحلال، فلو الإحلال نفسه فشل فيه رجوع يدوي.
        """
        import os as _os
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        if path.exists():
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            _os.fsync(fh.fileno())
        _os.replace(tmp, path)

    def _snapshot(self, cid: str) -> str:
        """نسخة كاملة من الحي (مهارات + إعداد) ببيان وبصمات، قبل أي لمس."""
        dest = self.dir / cid
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        skills = self._skills_dir()
        if skills.exists():
            shutil.copytree(skills, dest / "skills", dirs_exist_ok=True)
        cfgp = self._config_path()
        if cfgp.exists():
            shutil.copy2(cfgp, dest / "config.toml")
        # تعديل الكود محتاج نسخة من الكود نفسه، وإلا "الرجوع" مش رجوع.
        code = self.code_root / "agent"
        if self.code_edit_enabled() and code.is_dir():
            shutil.copytree(code, dest / "agent", dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        # F10: بيان بالملفات وبصماتها — النسخة اللي ملهاش بيان مش نسخة،
        # لأن محدش يقدر يقول إنها كاملة.
        manifest = {}
        for f in sorted(dest.rglob("*")):
            if f.is_file() and f.name != "MANIFEST.json":
                manifest[str(f.relative_to(dest))] = _sha(f.read_bytes())
        (dest / "MANIFEST.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        return str(dest)

    def _stage(self, cid: str) -> Path:
        """نسخة العمل اللي التغيير بيتطبّق عليها وبيتقيّم عليها.

        مبنية من النسخة الأم، ومفيش أي كتابة عليها بتوصل للحي.
        """
        stage = self.dir / f"{cid}.stage"
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        shutil.copytree(self.dir / cid, stage)
        (stage / "MANIFEST.json").unlink(missing_ok=True)
        return stage

    def verify_snapshot(self, cid: str, check_live: bool = True) -> dict:
        """F6: الحالة اللي على القرص، مش النية.

        فحصان: النسخة نفسها مطابقة لبيانها؟ والحالة الحالية مطابقة للنسخة؟
        الأول بيكشف نسخة تالفة، والتاني بيكشف رجوع ما اتمش.
        """
        src = self.dir / cid
        man = src / "MANIFEST.json"
        if not src.exists() or not man.exists():
            return {"ok": False, "reason": "مفيش بيان للنسخة"}
        manifest = json.loads(man.read_text(encoding="utf-8"))
        skills = self._skills_dir()
        bad, corrupt = [], []
        for rel, digest in manifest.items():
            stored = src / rel
            if not stored.exists() or _sha(stored.read_bytes()) != digest:
                corrupt.append(rel)
            if not check_live:
                continue
            if rel.startswith("skills/"):
                target = skills / rel.split("skills/", 1)[1]
            elif rel == "config.toml":
                target = self._config_path()
            else:
                continue
            if not target.exists() or _sha(target.read_bytes()) != digest:
                bad.append(rel)
        return {"ok": not bad and not corrupt, "mismatched": bad,
                "corrupt": corrupt, "files": len(manifest)}

    def _restore(self, cid: str) -> bool:
        """رجوع كامل للنسخة: اللي اتضاف بعدها بيتشال، واللي اتغيّر بيرجع."""
        src = self.dir / cid
        if not src.exists():
            return False
        skills = self._skills_dir()
        if (src / "skills").exists():
            if skills.exists():
                shutil.rmtree(skills, ignore_errors=True)
            shutil.copytree(src / "skills", skills, dirs_exist_ok=True)
        elif skills.exists():
            # النسخة بتقول مكنش فيه مهارات، فالحي لازم يطابقها.
            shutil.rmtree(skills, ignore_errors=True)
        if (src / "config.toml").exists():
            shutil.copy2(src / "config.toml", self._config_path())
        # تعديل الكود: النسخة فيها agent/، فرجوعها لازم يرجّع الملفات دي كمان.
        if (src / "agent").is_dir() and self.code_edit_enabled():
            for f in sorted((src / "agent").rglob("*")):
                if not f.is_file():
                    continue
                rel = "agent/" + str(f.relative_to(src / "agent")).replace("\\", "/")
                if rel in CODE_EDIT_PROTECTED:
                    continue
                target = self.code_root / rel
                self._atomic_write(target, f.read_text(encoding="utf-8"))
        # الرجوع بيتأكد من القرص، وبيرجع False لو الحالة مش مطابقة للنسخة.
        return bool(self.verify_snapshot(cid).get("ok"))

    # -- بوابة الموافقة: مكان واحد ----------------------------------
    def _approval_key(self, tool: str, change_id: str) -> str:
        """مفتاح الموافقة بنفس شكل مفتاح الحلقة، فموافقة الشات بتفتح التطبيق."""
        from .actions import idempotency_key
        return idempotency_key(tool, {"change_id": str(change_id)})

    def approval_key(self, change_id: str, tool: str = APPLY_TOOL) -> str:
        """مفتاح الموافقة لتغيير معيّن — للعرض والاختبار، مش للقرار."""
        return self._approval_key(tool, change_id)

    def _gate(self, tool: str, change_id: str, label: str = "التطبيق") -> dict:
        """البوابة الوحيدة قبل أي كتابة على الحي.

        مفيش دالة في الملف ده بتوافق. لو مفيش موافقة مسجّلة، بنعمل **طلب**
        موافقة (سطر معلّق في ActionLog)، والقرار بتاعه بيتاخد في
        `ActionLog.decide` بس — من الشات أو التطبيق أو أمر approve.
        """
        actions = getattr(self.agent, "actions", None)
        if actions is None:
            return {"ok": False, "code": "no_approval_channel",
                    "reason": "مفيش سجل موافقات في العملية دي، فمفيش إذن للتطبيق"}
        key = self._approval_key(tool, change_id)
        if actions.is_approved(key):
            row = None
            try:
                row = actions.approval_for(key)
            except Exception:
                row = None
            return {"ok": True, "key": key,
                    "approval_id": int(row["id"]) if row else None}
        approval_id = actions.request_approval(key, tool, {"change_id": str(change_id)})
        return {"ok": False, "code": "needs_approval", "approval_id": approval_id,
                "key": key,
                "reason": (f"{label} محتاج موافقة صريحة. الموافقة رقم {approval_id}: "
                           "قول «وافق " f"{approval_id}» في الشات، أو من شاشة "
                           "الموافقات في التطبيق.")}

    def _note_approval(self, cid: str, approval_id: int | None) -> None:
        if approval_id is None:
            return
        with self._lock:
            self.db.execute("UPDATE self_changes SET approval_id=? WHERE id=?",
                            (int(approval_id), cid))
            self.db.commit()

    def _mark_awaiting(self, cid: str, approval_id: int | None) -> None:
        with self._lock:
            self.db.execute(
                "UPDATE self_changes SET status='awaiting_approval',"
                " approval_id=COALESCE(?, approval_id) WHERE id=? AND status='proposed'",
                (approval_id, cid))
            self.db.commit()

    # -- التطبيق ---------------------------------------------------
    def apply(self, change_id: str) -> dict:
        """يطبّق تغييرًا معتمدًا: نسخة معزولة ← تقييم ← ترقية، أو رجوع بالسبب.

        الترتيب مقصود: الحي ما بيتلمسش قبل الترقية، فالتغيير اللي بيقلل
        النتيجة بيتمسح وهو لسه على النسخة.
        """
        row = self.get(change_id)
        if not row:
            return {"ok": False, "code": "not_found"}
        if row["status"] not in ("proposed", "awaiting_approval"):
            return {"ok": False, "code": "not_proposed", "status": row["status"]}
        payload = json.loads(row["payload"]) if row["payload"].startswith("{") \
            else row["payload"]
        kind = row["kind"]

        gate = self._gate(APPLY_TOOL, change_id)
        if not gate["ok"]:
            if gate.get("code") == "needs_approval":
                self._mark_awaiting(change_id, gate.get("approval_id"))
            return {"ok": False, **gate, "change_id": change_id}
        # السجل بيقول بأي موافقة اتنفذ، حتى لو الحلقة هي اللي طلبتها.
        self._note_approval(change_id, gate.get("approval_id"))

        # الفرق اللي اتوافق عليه هو اللي بيتطبّق: لو الحي اتغيّر بعده،
        # بنوقف ونطلب اقتراحًا جديدًا بدل ما نطبّق حاجة تانية.
        try:
            diff_now = self.preview(kind, payload)
        except Exception as exc:
            return self._decide(change_id, "reverted", {}, {},
                                note=f"الفرق مش محسوب: {type(exc).__name__}: {exc}",
                                evidence="live_untouched=true",
                                code="apply_failed")
        if row["diff"] and diff_now != row["diff"]:
            return {"ok": False, "code": "stale_proposal",
                    "reason": "الحي اتغيّر بعد الاقتراح، فالفرق المعروض مش هو "
                              "اللي هيتطبّق. اعمل اقتراحًا جديدًا.",
                    "diff_now": diff_now}

        snap = self._snapshot(change_id)
        if kind in STAGED:
            return self._apply_staged(change_id, kind, payload, snap, diff_now)
        return self._apply_in_place(change_id, kind, payload, snap, diff_now)

    def _apply_staged(self, cid: str, kind: str, payload, snap: str,
                      diff_now: str) -> dict:
        before = self.evaluate(Path(snap))
        stage = self._stage(cid)
        try:
            note = self._perform(kind, payload, root=stage)
        except Exception as exc:
            # مفيش حاجة وصلت للحي؛ النسخة كافية كدليل.
            return self._decide(cid, "reverted", before, before,
                                note=f"فشل التطبيق على النسخة: {type(exc).__name__}: {exc}",
                                snapshot=snap, diff=diff_now,
                                evidence="live_untouched=true; stage=discarded",
                                stage=str(stage), code="apply_failed")
        check = self._stage_check(kind, payload, stage)
        if not check["ok"]:
            return self._decide(cid, "reverted", before, before,
                                note="النسخة مش سليمة بعد التغيير: "
                                     + "؛ ".join(check["problems"]),
                                snapshot=snap, diff=diff_now,
                                evidence="live_untouched=true; stage=discarded",
                                stage=str(stage), code="stage_check_failed")
        after = self.evaluate(stage)
        if before["score"] < 0 or after["score"] < 0:
            return self._decide(cid, "reverted", before, after,
                                note="التقييم مش قادر يشتغل، ومفيش دليل نجاح "
                                     "من غيره؛ التغيير ما اترقّاش.",
                                snapshot=snap, diff=diff_now,
                                evidence="live_untouched=true; eval_error=true",
                                stage=str(stage), code="eval_error")
        if after["score"] < before["score"]:
            return self._decide(cid, "reverted", before, after,
                                note=(note + " — رُفض تلقائيًا: التقييم نزل "
                                      f"{before['score']} → {after['score']}، "
                                      "والتغيير مالمسش الحي").strip(),
                                snapshot=snap, diff=diff_now,
                                evidence="live_untouched=true; stage=discarded",
                                stage=str(stage), code="reverted")
        try:
            # تغيير الموديل معناه إن config.toml بيحمل القيمة الجديدة، فبنكتبه
            # ويتحفظ .bak منه حتى لو القيمة هي هي (ده دليل الكتابة).
            promoted = self._promote(
                stage, force=("config.toml",) if kind == "model_set" else ())
        except Exception as exc:
            restored = self._restore(cid)
            verified = self.verify_snapshot(cid).get("ok") if restored else False
            return self._decide(cid, "reverted", before, after,
                                note=(f"الترقية فشلت: {type(exc).__name__}: {exc} — "
                                      + ("ورجعنا النسخة القديمة، والحي مطابق لها."
                                         if verified else
                                         "والرجوع نفسه ما اتأكدش؛ راجع الحي.")),
                                snapshot=snap, diff=diff_now,
                                evidence=(f"promote_failed=true; "
                                          f"restored={str(bool(verified)).lower()}; "
                                          f"live_untouched=false"),
                                stage=str(stage),
                                code="reverted" if verified else "rollback_failed")
        self._post_promote(kind, payload)
        evidence = ("promoted=" + (",".join(
            f"{rel}:{digest}" for rel, digest in promoted["digests"].items()) or "none")
            + f"; changed={len(promoted['changed'])}; verified_on_disk=true")
        return self._decide(cid, "applied", before, after, note=note,
                            snapshot=snap, diff=diff_now, evidence=evidence,
                            stage=str(stage), code="applied",
                            extra={"changed": promoted["changed"]})

    def _apply_in_place(self, cid: str, kind: str, payload, snap: str,
                        diff_now: str) -> dict:
        """أنواع بتعيش بره النسخة (الذاكرة/سجل MCP): تطبيق في المحل مع رجوع.

        مفيش نسخة تتقيّم عليها لأن التغيير مش في المهارات ولا الإعداد، وده
        مكتوب في السجل (evidence=in_place) بدل ما يتخبّى.
        """
        before = self.evaluate()
        # pref_set بيعيش في الذاكرة مش في النسخة، فالرجوع محتاج القيمة القديمة
        # بالحرف. بتتسجل في الدليل قبل التطبيق، وإلا "الرجوع" بيبقى تخمين.
        previous = ""
        if kind == "pref_set":
            key = str((payload if isinstance(payload, dict) else {}).get("key", "")).strip()
            try:
                previous = self.agent.memory.get_pref(key, "")
            except Exception:
                previous = ""
        try:
            note = self._perform(kind, payload, root=None)
        except Exception as exc:
            restored = self._restore(cid)
            return self._decide(cid, "reverted", before, before,
                                note=f"فشل التطبيق: {type(exc).__name__}: {exc}",
                                snapshot=snap, diff=diff_now,
                                evidence=f"in_place=true; previous={previous!r}; "
                                         f"restored={str(bool(restored)).lower()}",
                                code="apply_failed")
        after = self.evaluate()
        if before["score"] < 0 or after["score"] < 0:
            restored = self._restore(cid)
            return self._decide(cid, "reverted", before, after,
                                note="التقييم مش قادر يشتغل، فرجعنا النسخة.",
                                snapshot=snap, diff=diff_now,
                                evidence=f"in_place=true; "
                                         f"restored={str(bool(restored)).lower()}",
                                code="eval_error")
        if after["score"] < before["score"]:
            restored = self._restore(cid)
            verified = self.verify_snapshot(cid).get("ok") if restored else False
            return self._decide(cid, "reverted", before, after,
                                note=(note + " — رُفض تلقائيًا: التقييم نزل "
                                      f"{before['score']} → {after['score']}").strip(),
                                snapshot=snap, diff=diff_now,
                                evidence=f"in_place=true; "
                                         f"restored={str(bool(verified)).lower()}",
                                code="reverted" if verified else "rollback_failed")
        return self._decide(cid, "applied", before, after, note=note,
                            snapshot=snap, diff=diff_now,
                            evidence="in_place=true; no_stage=kind_lives_outside_copy",
                            code="applied")

    def _decide(self, cid: str, status: str, before: dict, after: dict,
                note: str = "", snapshot: str = "", evidence: str = "",
                diff: str = "", stage: str = "", code: str = "",
                extra: dict | None = None) -> dict:
        with self._lock:
            self.db.execute(
                "UPDATE self_changes SET status=?, before_score=?, after_score=?,"
                " before_total=?, after_total=?, note=?, snapshot=?, decided_at=?,"
                " evidence=?, diff=CASE WHEN ?='' THEN diff ELSE ? END,"
                " stage=CASE WHEN ?='' THEN stage ELSE ? END WHERE id=?",
                (status, before.get("score"), after.get("score"),
                 before.get("total"), after.get("total"), note, snapshot,
                 time.time(), evidence, diff, diff, stage, stage, cid))
            self.db.commit()
        out = {"ok": status == "applied", "code": code or status, "id": cid,
               "status": status, "before": before, "after": after,
               "note": note, "evidence": evidence, "diff": diff}
        out.update(extra or {})
        return out

    def _promote(self, stage: Path, force=()) -> dict:
        """نقل اللي اتغيّر من النسخة للحي، والدليل من القرص بعد الكتابة."""
        changed, digests = [], {}
        for f in sorted(stage.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(stage)
            if rel.name == "MANIFEST.json" or f.suffix == ".bak" \
                    or f.name.endswith(".tmp"):
                continue
            target = self._live_path(rel)
            if target is None:
                continue
            data = f.read_bytes()
            digest = _sha(data)
            key = str(rel).replace("\\", "/")
            if key not in force and target.exists() \
                    and _sha(target.read_bytes()) == digest:
                continue
            self._atomic_write(target, data.decode("utf-8"))
            if _sha(target.read_bytes()) != digest:
                raise SelfDevError(f"{rel} مش مطابق بعد الكتابة")
            changed.append(key)
            digests[key] = digest[:16]
        return {"changed": changed, "digests": digests}

    def _stage_check(self, kind: str, payload, stage: Path) -> dict:
        """اختبار التغيير نفسه على النسخة، مش درجة الإيفالز بس."""
        from .skills import load_skills
        data = payload if isinstance(payload, dict) else {}
        problems: list[str] = []
        cfgp = stage / "config.toml"
        if cfgp.exists():
            try:
                import tomllib
                parsed = tomllib.loads(cfgp.read_text(encoding="utf-8"))
            except Exception as exc:
                parsed = None
                problems.append(f"config.toml مش بيتقرأ: {type(exc).__name__}: {exc}")
        else:
            parsed = None
            if kind == "model_set":
                problems.append("مفيش config.toml على النسخة")
        if kind in ("skill_add", "skill_edit"):
            name = str(data.get("name", "")).strip()
            if not name.endswith(".md"):
                name += ".md"
            name = Path(name).name
            stem = name[:-3]
            loaded = load_skills(stage / "skills")
            known = {s.name for s in loaded} | {Path(s.path).stem for s in loaded}
            if stem not in known:
                problems.append(f"المهارة {stem} مش موجودة على النسخة بعد التطبيق")
            written = stage / "skills" / name
            if not written.is_file():
                problems.append(f"ملف المهارة {name} مش مكتوب على النسخة")
            elif written.read_text(encoding="utf-8").strip() \
                    != str(data.get("body", "")).strip():
                problems.append("نص المهارة على النسخة مش اللي اتكتب")
        if kind == CODE_EDIT_KIND:
            # الكود بيتفحص على النسخة قبل الترقية: ملف مش موجود، نص مختلف،
            # أو ملف Python مش بيتصرّف = التغيير ما يترقّاش.
            try:
                target, rel = self._code_edit_target(data, root=stage)
            except ValueError as exc:
                problems.append(str(exc))
            else:
                body = str(data.get("body", ""))
                if not target.is_file():
                    problems.append(f"{rel} مش موجود على النسخة بعد التطبيق")
                elif target.read_text(encoding="utf-8").strip() != body.strip():
                    problems.append(f"{rel} على النسخة مش اللي اتكتب")
                elif rel.endswith(".py"):
                    import py_compile
                    probe = str(target) + ".check"
                    try:
                        py_compile.compile(str(target), cfile=probe, doraise=True)
                    except Exception as exc:
                        problems.append(f"{rel} مش بيتصرّف: {exc}")
                    finally:
                        Path(probe).unlink(missing_ok=True)
        if kind == "model_set":
            provider = str(data.get("provider", "")).strip()
            chat = str(((parsed or {}).get("routes") or {}).get("chat", ""))
            if chat != provider:
                problems.append(f"config.toml على النسخة بيقول chat = {chat!r} مش {provider!r}")
        return {"ok": not problems, "problems": problems}

    def _post_promote(self, kind: str, payload) -> None:
        """بعد الترقية بس: الحالة الحيّة في الذاكرة تتحدّث."""
        data = payload if isinstance(payload, dict) else {}
        if kind in ("skill_add", "skill_edit"):
            try:
                from .skills import load_skills
                self.agent.skills = load_skills(str(self._skills_dir()))
            except Exception:
                pass
        elif kind == "model_set":
            try:
                self.cfg.routes["chat"] = str(data.get("provider", "")).strip()
            except Exception:
                pass

    def _perform(self, kind: str, payload, root: Path | None = None) -> str:
        """ينفّذ التغيير المسموح. مفيش أي مسار هنا بيلمس كود أو صلاحية.

        `root` = النسخة اللي بنكتب عليها. None معناه نوع بيعيش بره النسخة.
        """
        data = payload if isinstance(payload, dict) else {}
        if kind in ("skill_add", "skill_edit"):
            if root is None:
                raise ValueError("التغيير ده محتاج نسخة يتحسب عليها")
            name = str(data.get("name", "")).strip()
            body = str(data.get("body", ""))
            if not name:
                raise ValueError("المهارة بلا اسم")
            if not name.endswith(".md"):
                name += ".md"
            target = Path(root) / "skills" / Path(name).name
            target.parent.mkdir(parents=True, exist_ok=True)
            self._atomic_write(target, body)
            return f"مهارة {target.name}"
        if kind == CODE_EDIT_KIND:
            if root is None:
                raise ValueError("التغيير ده محتاج نسخة يتحسب عليها")
            target, rel = self._code_edit_target(data, root=root)
            body = str(data.get("body", ""))
            if not body.strip():
                raise ValueError("التعديل فاضي — مش هستبدل ملف بكلام فاضي")
            self._atomic_write(target, body)
            return f"كود {rel}"
        if kind == "pref_set":
            key = str(data.get("key", "")).strip()
            value = str(data.get("value", ""))
            if not key:
                raise ValueError("التفضيل بلا مفتاح")
            self.agent.memory.set_pref(key, value)
            return f"تفضيل {key}"
        if kind == "model_set":
            if root is None:
                raise ValueError("التغيير ده محتاج نسخة يتحسب عليها")
            name = str(data.get("provider", "")).strip()
            names = [p.name for p in self.cfg.providers]
            if name not in names:
                raise ValueError(f"مزود غير معروف: {name}")
            # تغيير في الذاكرة بس بيتبخر مع أول إعادة تشغيل، والسجل هيقول
            # «مطبّق». فالكتابة في config.toml جزء من التغيير، مش زيادة.
            cfgp = Path(root) / "config.toml"
            if not cfgp.exists():
                raise ValueError("مفيش config.toml أكتب فيه — التغيير مش هيعيش")
            text = cfgp.read_text(encoding="utf-8")
            self._atomic_write(cfgp, self._route_text(text, name))
            return f"الموديل الأساسي: {name} (اتكتب في config.toml)"
        if kind == "mcp_add":
            name = str(data.get("name", "")).strip()
            command = str(data.get("command", "")).strip()
            if not name or not command:
                raise ValueError("سيرفر الأدوات محتاج اسم وأمر")
            return str(self.agent.tools.mcp_register(name, command))
        raise ValueError(f"نوع غير مدعوم: {kind}")

    def _code_edit_target(self, data: dict, root: Path | None = None) -> tuple[Path, str]:
        """مسار التعديل بعد فحصه. أي مسار بره المسموح = رفض بالاسم."""
        raw = str(data.get("path", "")).strip().replace("\\", "/")
        if not raw:
            raise ValueError("التعديل بلا مسار")
        if raw.startswith("/") or ":" in raw or ".." in Path(raw).parts:
            raise ValueError(f"مسار مرفوض: {raw}")
        rel = "/".join(part for part in raw.split("/") if part not in ("", "."))
        if rel in CODE_EDIT_PROTECTED:
            raise ValueError(f"الملف ده محمي من التعديل الذاتي: {rel}")
        if not any(rel.startswith(prefix) for prefix in CODE_EDIT_ROOTS):
            raise ValueError(f"التعديل مسموح في {', '.join(CODE_EDIT_ROOTS)} بس — مرفوض: {rel}")
        base = Path(root) if root is not None else self.code_root
        target = (base / rel).resolve()
        base_resolved = base.resolve()
        if not target.is_relative_to(base_resolved):
            raise ValueError(f"المسار بيخرج بره مجلد التطبيق: {rel}")
        return target, rel

    @staticmethod
    def _route_text(text: str, name: str) -> str:
        """نص config.toml بعد ضبط `chat` في قسم [routes] — بلا كتابة."""
        if "[routes]" not in text:
            text = text.rstrip() + '\n\n[routes]\n'
        lines = text.splitlines()
        out, in_routes, done = [], False, False
        for line in lines:
            if line.strip().startswith("["):
                in_routes = line.strip() == "[routes]"
            if in_routes and line.split("=")[0].strip() == "chat":
                out.append(f'chat = "{name}"')
                done = True
                continue
            out.append(line)
        if not done:
            idx = next((i for i, l in enumerate(out)
                        if l.strip() == "[routes]"), None)
            out.insert(idx + 1 if idx is not None else len(out),
                       f'chat = "{name}"')
        return "\n".join(out).rstrip() + "\n"

    # -- نقطة الدخول الواحدة ----------------------------------------
    def run(self, action: str, **fields) -> dict:
        """الأداة والـendpoint والأمر بيدخلوا من هنا — مسار واحد بس.

        الحقول مسطّحة (اسم/نص/مفتاح/قيمة/مزود/أمر) لأن أدوات الوكيل بترفض
        الكائنات المتداخلة؛ التحويل لكائن التغيير بيحصل هنا مرة واحدة.
        """
        action = str(action or "").strip().lower()
        if action == "propose":
            kind = str(fields.get("kind", "")).strip()
            payload = self.payload_for(kind, fields)
            return self.propose(kind, payload)
        if action == "apply":
            return self.apply(str(fields.get("change_id", "")).strip())
        if action in ("reject", "refuse"):
            return self.reject(str(fields.get("change_id", "")).strip(),
                               str(fields.get("reason", "")))
        if action == "undo":
            return self.undo(str(fields.get("change_id", "")).strip())
        if action == "history":
            try:
                limit = int(fields.get("limit", 20) or 20)
            except (TypeError, ValueError):
                limit = 20
            limit = max(1, min(limit, 200))
            return {"ok": True, "code": "history",
                    "changes": self.history(limit), "summary": self.summary()["counts"]}
        if action == "show":
            row = self.get(str(fields.get("change_id", "")).strip())
            if not row:
                return {"ok": False, "code": "not_found"}
            return {"ok": True, "code": "show", "change": row}
        return {"ok": False, "code": "unknown_action", "action": action,
                "reason": "الأفعال المتاحة: propose, apply, undo, history, show"}

    @staticmethod
    def payload_for(kind: str, fields: dict) -> dict:
        def s(name: str) -> str:
            return str(fields.get(name, "") or "")
        if kind in ("skill_add", "skill_edit"):
            return {"name": s("name"), "body": s("body")}
        if kind == "pref_set":
            return {"key": s("key"), "value": s("value")}
        if kind == "model_set":
            return {"provider": s("provider")}
        if kind == "mcp_add":
            return {"name": s("name"), "command": s("command")}
        return {}

    # -- السجل والرجوع اليدوي ---------------------------------------
    def get(self, change_id: str) -> dict | None:
        with self._lock:
            row = self.db.execute("SELECT * FROM self_changes WHERE id=?",
                                  (change_id,)).fetchone()
            return dict(row) if row else None

    def history(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM self_changes ORDER BY created_at DESC LIMIT ?",
                (limit,)).fetchall()
            return [dict(r) for r in rows]

    def reject(self, change_id: str, reason: str = "") -> dict:
        """رفض اقتراح من غير تنفيذ: بيتسجل بحالته وسببه."""
        row = self.get(change_id)
        if not row:
            return {"ok": False, "code": "not_found"}
        if row["status"] not in ("proposed", "awaiting_approval"):
            return {"ok": False, "code": "not_proposed", "status": row["status"]}
        note = "مرفوض" + (f": {reason}" if reason else " بطلب من صاحب الحساب")
        self._decide(change_id, "rejected", {}, {}, note=note,
                     evidence="live_untouched=true; rejected_by_owner=true",
                     code="rejected")
        return {"ok": True, "code": "rejected", "change_id": change_id,
                "status": "rejected", "note": note}

    def undo(self, change_id: str) -> dict:
        """رجوع لنسخة التغيير — بيتطلب موافقة زي التطبيق، لأنه كتابة على الحي."""
        row = self.get(change_id)
        if not row:
            return {"ok": False, "code": "not_found"}
        if row["status"] not in ("applied", "reverted"):
            return {"ok": False, "code": "not_undoable", "status": row["status"]}
        gate = self._gate(UNDO_TOOL, change_id, label="الرجوع")
        if not gate["ok"]:
            return {"ok": False, **gate, "change_id": change_id}
        self._note_approval(change_id, gate.get("approval_id"))
        snap = row["snapshot"] or change_id
        if not self._restore(snap):
            return {"ok": False, "code": "no_snapshot",
                    "reason": "مفيش نسخة مطابقة أرجع لها؛ الحي ما اتغيّرش."}
        with self._lock:
            self.db.execute(
                "UPDATE self_changes SET status='undone', decided_at=?,"
                " evidence=CASE WHEN evidence='' THEN ? ELSE evidence || ' | ' || ? END"
                " WHERE id=?",
                (time.time(), "undone_by_user", "undone_by_user", change_id))
            self.db.commit()
        return {"ok": True, "code": "undone", "id": change_id, "snapshot": snap}

    def summary(self) -> dict:
        rows = self.history(200)
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        return {"counts": counts, "recent": rows[:10],
                "gate": {"tool": APPLY_TOOL, "approval": "human_only",
                         "staged_kinds": sorted(STAGED),
                         "in_place_kinds": sorted(IN_PLACE)}}

    # -- عرض للناس ---------------------------------------------------
    @staticmethod
    def render_result(out: dict) -> str:
        """نص عربي مختصر للأداة/الأمر: نفس الحقول اللي في السجل."""
        code = str(out.get("code", ""))
        if code == "proposed":
            return (f"اقتراح مسجّل: {out.get('kind')} — المعرّف {out.get('id')}\n"
                    f"{out.get('diff') or '(مفيش تغيير)'}\n"
                    f"للتطبيق: selfdev_apply change_id={out.get('id')} "
                    "(محتاج موافقة صريحة قبل ما يوصل للحي).")
        if code == "needs_approval":
            return (f"محتاج موافقة قبل التنفيذ: {out.get('reason')}\n"
                    f"الطلب على التغيير {out.get('change_id', '')} لسه ما اتنفذش.")
        if code == "applied":
            changed = out.get("changed") or []
            before, after = out.get("before") or {}, out.get("after") or {}
            return (f"اتطبّق: {out.get('id')} — التقييم "
                    f"{before.get('score')}/{before.get('total')} → "
                    f"{after.get('score')}/{after.get('total')}\n"
                    f"الملفات اللي وصلت للحي: {', '.join(changed) or 'مفيش تغيير في الملفات'}\n"
                    f"الدليل: {out.get('evidence')}")
        if code == "reverted":
            before, after = out.get("before") or {}, out.get("after") or {}
            return (f"اترفض ورجع: {out.get('id')} — التقييم "
                    f"{before.get('score')}/{before.get('total')} → "
                    f"{after.get('score')}/{after.get('total')}\n"
                    f"السبب: {out.get('note')}\nالدليل: {out.get('evidence')}")
        if code == "rollback_failed":
            return (f"فشل والرجوع ما اتأكدش: {out.get('id')} — {out.get('note')}\n"
                    "راجع الحي قبل أي محاولة تانية.")
        if code == "undone":
            return f"اترجّع التغيير {out.get('id')} من نسخته، والحي مطابق للنسخة."
        if code == "history":
            lines = [f"{k}: {v}" for k, v in (out.get("summary") or {}).items()]
            for row in out.get("changes", [])[:10]:
                lines.append(f"- {row['id']} | {row['kind']} | {row['status']} | "
                             f"{row.get('before_score')}→{row.get('after_score')}"
                             + (f" | {row['note'][:80]}" if row.get("note") else ""))
            return "سجل تطوير النفس:\n" + "\n".join(lines or ["(فاضي)"])
        if code == "show":
            row = out.get("change") or {}
            return (f"{row.get('id')} | {row.get('kind')} | {row.get('status')}\n"
                    f"الاقتراح: {row.get('payload')}\nالفرق:\n{row.get('diff')}\n"
                    f"قبل/بعد: {row.get('before_score')}/{row.get('before_total')} → "
                    f"{row.get('after_score')}/{row.get('after_total')}\n"
                    f"ملاحظة: {row.get('note')}\nالدليل: {row.get('evidence')}\n"
                    f"النسخة: {row.get('snapshot')}\nالنسخة المجرّبة: {row.get('stage')}")
        if code == "stale_proposal":
            return f"مرفوض: {out.get('reason')}\nالفرق الحالي:\n{out.get('diff_now')}"
        return (f"مرفوض ({code}): {out.get('reason') or out.get('note') or ''}").strip()

    def close(self) -> None:
        self.db.close()
