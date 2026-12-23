"""إثبات الأثر: قراءة الهدف بعد الكتابة، ومقارنته بالمطلوب، ورجوع حقيقي.

v1.0.16 — بند ٢ من ترتيب البناء المعتمد (٢١ ديسمبر ٢٠٢٦).

القاعدة اللي الملف ده بيحققها: **الملف هو الحقيقة، مش رسالة الأداة**. الأداة
بترجع "اتكتب" وده مش دليل. بعد أي كتابة أو نقل أو حذف، بنقرا الأثر من القرص
ونقارنه باللي كان مطلوب، ولو مش مطابق الإجراء فاشل مهما كانت رسالة الأداة —
وبيترجع فعليًا، مش بيتسجل ويسيب الحالة نصها متطبق.

ثلاث طبقات، وكل واحدة ليها بياناتها لوحدها:

* ``Intent`` — إيه المطلوب: المسار بعد الحلّ، والصفة (هاش المحتوى، موجود
  وغير فاضي، مش موجود، اتنقل) والقيمة المتوقعة. بيتحسب من وسائط الأداة
  **قبل** التنفيذ، فالنية محفوظة حتى لو الوسائط اتغيّرت بعدين.
* ``Observation`` — إيه اللي اتشاف لما قُرِئ الهدف من القرص.
* ``Verdict`` — طابق ولا لأ، وليه، والفرق بالتفصيل.

والرجوع (``plan_undo`` / ``run_undo``) بيشتغل على **الصورة السابقة** اللي
اتاخدت وقت الحجز (``PreImage``): نسخة من الملف القديم قبل الكتابة فوقه. من
غير الصورة دي مفيش رجوع أبدًا، وبنقولها صريحة بدل ما ندّعي إننا رجعنا.

قاعدة أمان: الرجوع بيرفض يكتب فوق تغيير خارجي. لو الملف اتغيّر من برّه بعد
كتابتنا، مش بنمسح شغل حد تاني — بنوقف ونقول إن الحالة محتاجة إنسان.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

# أدوات بنعرف نثبت أثرها من القرص، ولكل واحدة الصفة اللي بتتقاس.
CONTENT_TOOLS = {"write_file"}                       # هاش المحتوى المطلوب
EXISTS_TOOLS = {"doc_write", "download_file",
                "prepare_files"}                     # موجود وغير فاضي
MOVE_TOOLS = {"move_file"}                           # الوجهة بهاش المصدر
DELETE_TOOLS = {"delete_file"}                       # الهدف مش موجود
FILE_TOOLS = CONTENT_TOOLS | EXISTS_TOOLS | MOVE_TOOLS | DELETE_TOOLS

# سقف الصورة السابقة: فوق كده بنحفظ الهاش بس، والرجوع بيبقى مستحيل ونقوله.
DEFAULT_PREIMAGE_LIMIT = 4 * 1024 * 1024


class EffectMismatch(RuntimeError):
    """الأثر مش مطابق للمطلوب — إجراء فاشل ولو الأداة قالت نجاح.

    بيحمل نفس الحقول اللي ``ToolError`` بيحملها (``compensated`` /
    ``uncertain`` / ``evidence``) عشان منفّذ الأداة يتعامل معاه بنفس الطريقة
    اللي بيعامل بيها فشل الأداة، من غير أي تعديل في اللي بينادي.
    """

    compensated = False
    uncertain = False
    evidence = ""

    def __init__(self, message: str, evidence: str = "",
                 compensated: bool = False, uncertain: bool = False):
        super().__init__(message)
        self.evidence = evidence
        self.compensated = compensated
        self.uncertain = uncertain


# -- بصمات ---------------------------------------------------------------
def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_newlines(data: bytes) -> bytes:
    """توحيد نهايات السطور: ويندوز بيكتب CRLF وهو بيحفظ نص فيه ``\n``.

    من غير التوحيد ده كل كتابة متعددة السطور على ويندوز كانت هتتقري "مخالفة"
    ويترجع عنها، وهي سليمة — والفرق كله في نهاية السطر.
    """
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def sha256_normalized(path: str | Path) -> str:
    return sha256_bytes(normalize_newlines(Path(path).read_bytes()))


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 256), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class Artifact:
    """حالة هدف واحدة زي ما هي على القرص دلوقتي."""

    kind: str = "missing"        # file | dir | missing
    sha256: str = ""
    size: int = 0

    def as_dict(self) -> dict:
        return {"kind": self.kind, "sha256": self.sha256, "size": self.size}

    def brief(self) -> str:
        if self.kind == "missing":
            return "مش موجود"
        if self.kind == "dir":
            return "مجلد"
        return f"{self.kind} {self.size}B sha256={self.sha256[:16]}…"

    @classmethod
    def of(cls, path: str | Path) -> "Artifact":
        p = Path(path)
        if not p.exists():
            return cls("missing")
        if p.is_dir():
            return cls("dir")
        try:
            return cls("file", sha256_file(p), p.stat().st_size)
        except OSError:
            return cls("unreadable")


# -- النية ---------------------------------------------------------------
@dataclass
class Intent:
    tool: str = ""
    verb: str = ""               # write | move | delete | exists
    predicate: str = ""          # content_sha256 | exists_nonempty | absent | moved
    target: str = ""             # المسار زي ما الأداة خدته
    resolved: str = ""           # المسار بعد الحلّ على القرص
    expected: Artifact = field(default_factory=Artifact)
    source: str = ""
    source_resolved: str = ""
    source_expected: Artifact = field(default_factory=Artifact)
    expected_norm: str = ""      # هاش المحتوى بعد توحيد نهايات السطور
    reason: str = ""             # لو مش قابل للتحقق، السبب هنا
    trusted_roots: bool = True

    def as_dict(self) -> dict:
        return {"tool": self.tool, "verb": self.verb,
                "predicate": self.predicate, "target": self.target,
                "resolved": self.resolved, "expected": self.expected.as_dict(),
                "source": self.source, "source_resolved": self.source_resolved,
                "source_expected": self.source_expected.as_dict(),
                "expected_norm": self.expected_norm,
                "reason": self.reason, "trusted_roots": self.trusted_roots}

    def to_json(self) -> str:
        return json.dumps(self.as_dict(), ensure_ascii=False)

    def brief(self) -> str:
        if self.reason:
            return f"مش قابل للتحقق: {self.reason}"
        if self.predicate == "moved":
            return (f"نقل {self.source} → {self.target} بهاش "
                    f"{self.source_expected.sha256[:16]}…")
        if self.predicate == "absent":
            return f"غياب {self.target}"
        if self.predicate == "content_sha256":
            return f"محتوى {self.target} = {self.expected.sha256[:16]}…"
        return f"{self.target} موجود وغير فاضي"


@dataclass
class PreImage:
    """نسخة الهدف قبل التنفيذ — المادة الوحيدة اللي الرجوع بيشتغل عليها."""

    existed: bool = False
    sha256: str = ""
    size: int = 0
    payload: str = ""            # مسار النسخة على القرص (لو اتحفظت)
    restorable: bool = True
    reason: str = ""

    def as_dict(self) -> dict:
        return {"existed": self.existed, "sha256": self.sha256, "size": self.size,
                "payload": self.payload, "restorable": self.restorable,
                "reason": self.reason}

    def to_json(self) -> str:
        return json.dumps(self.as_dict(), ensure_ascii=False)


@dataclass
class Observation:
    artifact: Artifact = field(default_factory=Artifact)
    error: str = ""
    read_at: float = 0.0

    def as_dict(self) -> dict:
        return {"artifact": self.artifact.as_dict(), "error": self.error,
                "read_at": self.read_at}


@dataclass
class Verdict:
    verdict: str = "unverifiable"     # matched | mismatch | unverifiable
    detail: str = ""
    differences: list = field(default_factory=list)

    @property
    def matched(self) -> bool:
        return self.verdict == "matched"

    def as_dict(self) -> dict:
        return {"verdict": self.verdict, "detail": self.detail,
                "differences": list(self.differences)}


# -- حلّ المسارات ---------------------------------------------------------
def resolve_target(raw: str, roots) -> str:
    """نفس قاعدة ``Tools._safe_path``: الهدف لازم يكون جوّه جذر مسموح.

    بنعيد نفس النتيجة اللي الأداة نفسها بتوصلها، عشان نتأكد من نفس الملف
    بالظبط مش من ملف شبهه.
    """
    raw = str(raw or "").strip()
    if not raw:
        return ""
    for base in roots or []:
        try:
            base_abs = Path(base).resolve()
            candidate = (base_abs / raw).resolve()
        except (OSError, RuntimeError):
            continue
        if candidate == base_abs or base_abs in candidate.parents:
            return str(candidate)
    return ""


# -- النية من وسائط الأداة ------------------------------------------------
def intent_for(tool: str, args: dict, roots, pre: PreImage | None = None,
               trusted_roots: bool = True) -> Intent:
    """يبني النية من وسائط الأداة **قبل** التنفيذ.

    الأداة اللي مالهاش صفة قياس معروفة بترجع نية فيها ``reason``، والمقصود
    إنها تتسجل "مش قابلة للتحقق" — مش إنها تنجح كأنها اتثبتت.
    """
    args = dict(args or {})
    intent = Intent(tool=tool, trusted_roots=bool(trusted_roots))
    if tool not in FILE_TOOLS:
        intent.reason = "مفيش صفة قياس للأداة دي (أثرها مش ملف على القرص)"
        return intent
    pre = pre or PreImage()
    if tool in CONTENT_TOOLS:
        intent.verb, intent.predicate = "write", "content_sha256"
        intent.target = str(args.get("path") or "")
        content = args.get("content", "")
        data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        intent.expected = Artifact("file", sha256_bytes(data), len(data))
        intent.expected_norm = sha256_bytes(normalize_newlines(data))
    elif tool in EXISTS_TOOLS:
        intent.verb, intent.predicate = "write", "exists_nonempty"
        intent.target = str(args.get("path") or args.get("output") or "")
        intent.expected = Artifact("file")
    elif tool in MOVE_TOOLS:
        intent.verb, intent.predicate = "move", "moved"
        intent.source = str(args.get("source") or "")
        intent.target = str(args.get("destination") or "")
        intent.source_expected = Artifact("file", pre.sha256, pre.size)
    else:  # delete
        intent.verb, intent.predicate = "delete", "absent"
        intent.target = str(args.get("path") or "")
        intent.expected = Artifact("missing")
    if not intent.target:
        intent.reason = "الأداة ماخدتش مسار واضح، فمفيش هدف يتقرأ"
        return intent
    intent.resolved = resolve_target(intent.target, roots)
    if intent.source:
        intent.source_resolved = resolve_target(intent.source, roots)
        if not intent.source_resolved:
            intent.reason = f"مسار المصدر مش جوّه مساحة العمل: {intent.source}"
            return intent
        if not pre.sha256:
            intent.reason = "مفيش صورة سابقة للمصدر، فمش عارف أتأكد من النقل"
            return intent
    if not intent.resolved:
        intent.reason = f"مسار الهدف مش جوّه مساحة العمل: {intent.target}"
    return intent


def _normalized_sha(path: str) -> str:
    try:
        return sha256_normalized(path)
    except OSError:
        return ""


def observe(intent: Intent) -> Observation:
    """قراءة الهدف الحقيقي من القرص (مش من رسالة الأداة)."""
    now = time.time()
    if not intent.resolved:
        return Observation(Artifact(), "مفيش مسار محلول", now)
    try:
        return Observation(Artifact.of(intent.resolved), "", now)
    except OSError as exc:
        return Observation(Artifact(), f"{type(exc).__name__}: {exc}", now)


def compare(intent: Intent, obs: Observation) -> Verdict:
    """مقارنة اللي اتقرا باللي كان مطلوب."""
    if intent.reason:
        return Verdict("unverifiable", intent.reason)
    if obs.error:
        return Verdict("unverifiable", f"تعذرت قراءة الهدف: {obs.error}")
    art = obs.artifact
    if intent.predicate == "content_sha256":
        if art.kind == "missing":
            parent = Path(intent.resolved).parent
            if not intent.trusted_roots and not parent.exists():
                # مساحة العمل نفسها مش موجودة: ده احتمال جذور غلط، مش فشل كتابة.
                return Verdict("unverifiable",
                               f"الهدف مش موجود والمجلد {parent} مش موجود — "
                               "جذور مساحة العمل مش متأكد منها")
            return Verdict("mismatch", "الأداة قالت اتكتب والملف مش موجود",
                           ["الملف مش موجود بعد الكتابة"])
        if art.kind != "file":
            return Verdict("mismatch", f"الهدف مش ملف عادي ({art.kind})",
                           [f"النوع {art.kind} بدل file"])
        if art.sha256 != intent.expected.sha256:
            if intent.expected_norm and _normalized_sha(intent.resolved) == intent.expected_norm:
                return Verdict("matched",
                               f"المحتوى مطابق بعد توحيد نهايات السطور "
                               f"({art.sha256[:16]}…)")
            return Verdict("mismatch",
                           f"المحتوى مختلف: مطلوب {intent.expected.sha256[:16]}… "
                           f"وموجود {art.sha256[:16]}…",
                           [f"الحجم: مطلوب {intent.expected.size} وموجود {art.size}",
                            f"الهاش: مطلوب {intent.expected.sha256} "
                            f"وموجود {art.sha256}"])
        return Verdict("matched", f"المحتوى مطابق {art.sha256[:16]}…")
    if intent.predicate == "exists_nonempty":
        if art.kind != "file":
            return Verdict("mismatch", f"الملف مش موجود ({art.kind})",
                           ["الملف مش موجود بعد التنفيذ"])
        if art.size <= 0:
            return Verdict("mismatch", "الملف موجود وفاضي", ["الحجم صفر"])
        return Verdict("matched", f"الملف موجود ({art.size} بايت)")
    if intent.predicate == "absent":
        if art.kind != "missing":
            return Verdict("mismatch", f"لسه موجود ({art.kind})",
                           ["الهدف لسه موجود بعد الحذف"])
        return Verdict("matched", "الهدف مش موجود زي ما كان مطلوب")
    if intent.predicate == "moved":
        src = Artifact.of(intent.source_resolved) if intent.source_resolved else Artifact()
        if art.kind != "file":
            return Verdict("mismatch", "الوجهة مش موجودة", ["الوجهة مش موجودة بعد النقل"])
        if art.sha256 != intent.source_expected.sha256:
            return Verdict("mismatch",
                           f"الوجهة محتواها مختلف عن المصدر "
                           f"({art.sha256[:16]}… ≠ {intent.source_expected.sha256[:16]}…)",
                           ["هاش الوجهة مختلف عن هاش المصدر قبل النقل"])
        if src.kind != "missing":
            return Verdict("mismatch", "المصدر لسه موجود بعد النقل",
                           ["المصدر لسه موجود"])
        return Verdict("matched", f"الوجهة مطابقة والمصدر اتشال "
                                 f"({art.sha256[:16]}…)")
    return Verdict("unverifiable", f"صفة قياس غير معروفة: {intent.predicate}")


# -- الرجوع --------------------------------------------------------------
def plan_undo(intent: Intent, pre: PreImage) -> list[dict]:
    """خطوات الرجوع للأداة دي، من الصورة السابقة.

    كل خطوة بتحمل الشرط اللي بيتأكد قبل تنفيذها (``guard_sha`` / ``guard_absent``)
    عشان الرجوع ما يمسحش تغيير خارجي.
    """
    steps: list[dict] = []
    if intent.verb == "write":
        if not pre.restorable:
            return []
        if pre.existed and pre.payload:
            steps.append({"op": "restore", "path": intent.resolved,
                          "payload": pre.payload, "sha256": pre.sha256,
                          "guard_sha": intent.expected.sha256,
                          "guard_norm": intent.expected_norm,
                          "detail": "استعادة النسخة اللي كانت قبل الكتابة"})
        elif not pre.existed:
            steps.append({"op": "delete", "path": intent.resolved,
                          "guard_sha": intent.expected.sha256,
                          "guard_norm": intent.expected_norm,
                          "detail": "مسح الملف اللي إحنا اللي أنشأناه"})
        return steps
    if intent.verb == "move":
        if not pre.restorable:
            return []
        steps.append({"op": "move_back", "path": intent.resolved,
                      "destination": intent.source_resolved,
                      "sha256": pre.sha256,
                      "guard_sha": intent.source_expected.sha256,
                      "detail": "إرجاع الملف لمكانه الأصلي"})
        return steps
    if intent.verb == "delete":
        if pre.existed and pre.payload and pre.restorable:
            steps.append({"op": "recreate", "path": intent.resolved,
                          "payload": pre.payload, "sha256": pre.sha256,
                          "guard_absent": True,
                          "detail": "إعادة الملف المحذوف من نسخته السابقة"})
        return steps
    return steps


def _is_ours(path, current: Artifact, step: dict) -> bool:
    """هل الملف اللي على القرص هو اللي إحنا كتبناه (بغض النظر عن نهايات السطور)؟"""
    if current.sha256 == step.get("guard_sha"):
        return True
    guard_norm = step.get("guard_norm")
    return bool(guard_norm) and _normalized_sha(str(path)) == guard_norm


def run_undo(steps: list[dict], strict: bool = True) -> list[dict]:
    """ينفّذ خطوات الرجوع ويرجّع نتيجة كل خطوة بصراحة.

    ``strict`` بيحمي من الكتابة فوق تغيير خارجي: بيتقفل في الرجوع اللي بيحصل
    بعد وقت (مجموعة أو أمر رجوع)، وبيتفتح في الرجوع اللحظي بعد قراءة مش
    مطابقة — ساعتها الاختلاف نفسه هو أثر التنفيذ اللي لسه خلصان، مش شغل حد
    تاني. أي خطوة بترفض بترجع ``ok=False`` بسببه؛ ومش بنكمل ولا بنقول إن
    الرجوع تم.
    """
    done: list[dict] = []
    for step in steps or []:
        op = step.get("op", "")
        path = Path(str(step.get("path") or ""))
        record = {"op": op, "path": str(path), "ok": False, "detail": step.get("detail", "")}
        try:
            current = Artifact.of(path)
            if op == "restore":
                if current.kind == "dir":
                    record["detail"] = "الهدف بقى مجلد — مش هكتب فوقه"
                elif current.kind == "file" and current.sha256 == step.get("sha256"):
                    record.update(ok=True, detail="النسخة القديمة موجودة أصلاً؛ مفيش حاجة تتعمل")
                elif strict and current.kind == "file" and not _is_ours(path, current, step):
                    record["detail"] = ("الأثر اتغيّر من برّه بعد كتابتنا — "
                                        "مش هكتب فوق تغيير مش بتاعي")
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(str(step.get("payload")), str(path))
                    after = Artifact.of(path)
                    record.update(ok=after.sha256 == step.get("sha256"),
                                  detail=("رجعت النسخة القديمة" if after.sha256 == step.get("sha256")
                                          else "النسخة اللي رجعت مش مطابقة للصورة السابقة"))
            elif op == "delete":
                if current.kind == "missing":
                    record.update(ok=True, detail="الملف مش موجود أصلاً")
                elif current.kind != "file":
                    record["detail"] = f"الهدف بقى {current.kind} — مش همسحه"
                elif strict and not _is_ours(path, current, step):
                    record["detail"] = "الملف اتغيّر بعد كتابتنا — مش همسح تغيير مش بتاعي"
                else:
                    path.unlink()
                    record.update(ok=not path.exists(), detail="اتمسح الملف اللي أنشأناه")
            elif op == "move_back":
                dest = Path(str(step.get("destination") or ""))
                if current.kind != "file":
                    record["detail"] = "الوجهة مش موجودة، مفيش حاجة أرجّعها"
                elif current.sha256 != step.get("guard_sha"):
                    record["detail"] = "الوجهة اتغيّرت بعد النقل — مش هرجّعها بالعافية"
                elif dest.exists() and Artifact.of(dest).sha256 == step.get("sha256"):
                    # النقل بقى نسخة: الأصل لسه موجود بنفس المحتوى. الرجوع
                    # الصح هو مسح الزيادة، مش إعلان الفشل.
                    path.unlink()
                    record.update(ok=not path.exists(),
                                  detail="المصدر كان موجود بنفس المحتوى — اتمسحت النسخة الزيادة")
                elif dest.exists():
                    record["detail"] = "المكان الأصلي بقى مشغول بملف تاني"
                else:
                    shutil.move(str(path), str(dest))
                    back = Artifact.of(dest)
                    record.update(ok=(back.kind == "file"
                                      and back.sha256 == step.get("sha256")
                                      and not path.exists()),
                                  detail="رجع الملف لمكانه الأصلي")
            elif op == "recreate":
                if current.kind == "file" and current.sha256 == step.get("sha256"):
                    record.update(ok=True,
                                  detail="الملف موجود بنفس المحتوى القديم؛ مفيش حاجة ترجع")
                elif current.kind != "missing":
                    record["detail"] = "الهدف رجع موجود بمحتوى تاني؛ مش هكتب فوقه"
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(str(step.get("payload")), str(path))
                    after = Artifact.of(path)
                    record.update(ok=after.sha256 == step.get("sha256"),
                                  detail="رجعت النسخة اللي كانت قبل الحذف")
            else:
                record["detail"] = f"عملية رجوع غير معروفة: {op}"
        except OSError as exc:
            record["detail"] = f"{type(exc).__name__}: {exc}"
        done.append(record)
        if not record["ok"]:
            break
    return done


def undo_summary(steps: list[dict]) -> str:
    if not steps:
        return "مفيش خطوات رجوع"
    return "؛ ".join(f"{s.get('op')}: {'تم' if s.get('ok') else 'فشل'} — "
                     f"{str(s.get('detail') or '')[:120]}" for s in steps)
