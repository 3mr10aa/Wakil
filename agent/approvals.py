"""تصنيف الفعل LOW/ASK — قرار عمرو 2026-12-22 (الجزء ب).

القاعدة بكلامه: «المهمة البسيطة أو منخفضة المخاطر تتنفذ تلقائي بلا أي موافقة.
أي شيء فيه مخاطرة عالية أو كتابة أو تعديل على شيء قائم ← يطلب إذن.»

LOW  = تلقائي: قراءة/بحث/عرض ملفات، GET على الويب، استرجاع ذاكرة، تحليل بيانات،
       معلومات نظام، قراءة مستندات، تخطيط، قراءة حالة المهام، حسابات في بيئة
       معزولة بلا أثر دائم.
ASK  = موافقة: أي كتابة/إنشاء/تعديل/نقل/حذف، أي تعديل على شيء قائم أو شغّال،
       أي أثر خارج الجهاز (بريد، POST/PUT/PATCH/DELETE، شراء/حجز)،
       تثبيت/إزالة، صلاحيات، أسرار، shell غير المصنف قراءة-فقط، تنفيذ كود له أثر.
غير معروف = ASK (فشل مغلق).

ثلاث قواعد حاكمة:
1. **التصنيف للفعل مش للأداة.** write_file على مسار جديد وعلى ملف قائم الاتنين
   ASK؛ والفرق الوحيد إن الأول ما بيلمسش حاجة موجودة.
2. **البوابة القائمة ما بتتخفّضش أبدًا.** لو `Tools.requires_approval` قال لازم
   موافقة (أو الأداة في actions.SENSITIVE)، النتيجة ASK مهما كان التصنيف —
   الجديد بيضيف طلب إذن، ما بيشيلش طلب موجود.
3. **الموديل ما بيحددش التصنيف.** التصنيف من الجداول هنا + وسائط الفعل، مش من
   نص الموديل ولا من محتوى أداة (حقن).
"""
from __future__ import annotations

import json

from .registry import ALWAYS_APPROVAL, CONDITIONAL_APPROVAL, READ_ONLY

LOW = "low"
ASK = "ask"

# أوامر shell الموسومة قراءة-فقط. أي حاجة برّا القائمة = ASK.
READ_ONLY_SHELL = {
    "ls", "dir", "pwd", "cat", "head", "tail", "wc", "grep", "rg", "find",
    "which", "where", "whoami", "date", "echo", "type", "file", "du", "df",
    "uname", "hostname", "env", "printenv", "stat", "tree", "sort", "uniq",
    "cut", "awk", "sed", "diff", "basename", "dirname", "realpath",
}

# جدول صريح: كل أداة في السجل لازم تكون في واحد من الاتنين.
# تست المصفوفة الذهبية بيفشل لو ظهرت أداة مسجّلة مش موجودة هنا.
LOW_TOOLS = set(READ_ONLY) - {"web_fetch", "deep_research"}
# أدوات مسجّلة لقيتها بلا تصنيف في المصفوفة الذهبية، وكلها إنشاء/كتابة:
# بتضيف سجل جديد أو ملف جديد أو بتشغّل كود. القاعدة الحرفية بتاعة عمرو
# («أي كتابة/إنشاء ← إذن») بتحطها ASK. (remember/add_reminder/add_task
# هي اللي هتحس بتقيلة في الاستخدام — مطروحة على عمرو في التقرير.)
ASK_TOOLS = (set(ALWAYS_APPROVAL) | set(CONDITIONAL_APPROVAL)
             | {"web_fetch", "deep_research",
                "add_reminder", "add_task", "complete_task", "remember",
                "convert_document", "download_file", "prepare_files",
                "prepare_booking", "prepare_order", "eval_run"})

MODES = {"ask_above_low", "strict"}
DEFAULT_MODE = "ask_above_low"


#: قوة التأكيد المطلوبة لكل مستوى خطر. السيرفر هو اللي بيقررها، والواجهات
#: (الويب والموبايل) بتنفّذ اللي بيوصلها — محدش فيهم يخفّف من عنده.
CONFIRM_NONE, CONFIRM_TAP, CONFIRM_TYPED = "none", "tap", "typed"

#: السطر اللي المستخدم بيكتبه بنفسه للفعل عالي الخطر. ثابت، عربي، قصير،
#: ومن غير أي معرّف تقني — عشان يتكتب من غير تبديل لوحة مفاتيح.
CONFIRM_LINE = "أوافق على التنفيذ"


def confirm_requirement(tool: str, args: dict | None = None) -> dict:
    """قوة التأكيد المطلوبة للفعل ده: none / tap / typed + النص المطلوب كتابته.

    المصدر هو تصنيف الخطر نفسه (``autonomy.risk_of``) مش رأي واجهة:
    low ⇒ none، medium ⇒ tap، high/critical ⇒ typed.
    """
    from .autonomy import risk_of
    risk = risk_of(str(tool or ""))
    if risk in ("high", "critical"):
        mode = CONFIRM_TYPED
    elif risk == "medium":
        mode = CONFIRM_TAP
    else:
        mode = CONFIRM_NONE
    # السطر المطلوب عربي خالص وقصير وثابت لكل الأفعال العالية: مفيش اسم أداة
    # ولا مسار ولا حروف لاتينية، فمفيش تبديل لوحة مفاتيح ولا نسخ آلي.
    # التفاصيل التقنية (الأداة والمدخلات) في جملة الأثر وبلوك التفاصيل تحت.
    text = CONFIRM_LINE if mode == CONFIRM_TYPED else ""
    return {"confirm": mode, "confirm_text": text, "risk": risk}


def confirm_matches(requirement: dict, typed: str | None) -> bool:
    """هل النص المكتوب مطابق للمطلوب؟ (مسافات زيادة مسموحة، حروف لأ)."""
    want = str(requirement.get("confirm_text") or "")
    got = " ".join(str(typed or "").split())
    return bool(want) and got == " ".join(want.split())


def approve_guard(row: dict | None, typed: str | None) -> dict | None:
    """بوابة الموافقة على السيرفر: بترجع رسالة خطأ لو التأكيد ناقص/غلط، وإلا None.

    القاعدة: الفعل HIGH/CRITICAL ما بيتنفذش غير بالسطر المطلوب مكتوب بالإيد،
    مهما كانت الواجهة اللي طلبت الموافقة. الواجهة بتعرض، والسيرفر بيفرض.
    """
    if row is None:
        return {"error": "الموافقة غير موجودة أو انتهت", "status": 404}
    try:
        args = json.loads(row.get("args_exact") or row.get("args") or "{}")
    except (TypeError, ValueError):
        args = {}
    need = confirm_requirement(str(row.get("tool") or ""), args)
    if need["confirm"] == CONFIRM_TYPED and not confirm_matches(need, typed):
        return {"error": "الموافقة دي محتاجة تكتب السطر بنفسك قبل ما تتنفذ.",
                "confirm": need["confirm"],
                "confirm_text": need["confirm_text"],
                "status": 400}
    return None


def effect_summary(tool: str, args: dict | None = None) -> str:
    """جملة واحدة بالعربي: إيه اللي هيحصل فعلاً لو عمرو وافق.

    الغرض إن الموافقة تبقى قرار مش ضغطة: المستخدم يقرأ الأثر قبل ما يقول أيوه.
    """
    a = args or {}
    path = str(a.get("path") or a.get("file") or a.get("target") or "")
    if tool in {"write_file", "doc_write"}:
        if path:
            return (f"لو وافقت: هيتكتب ملف «{path}» في مجلد العمل، "
                    "وأي محتوى قديم فيه هيتستبدل.")
        return "لو وافقت: هيتكتب ملف جديد في مجلد العمل."
    if tool == "move_file":
        src = str(a.get("source") or "")
        dst = str(a.get("destination") or "")
        if src and dst:
            return f"لو وافقت: «{src}» هيتنقل لـ«{dst}»، ومش هيفضل في مكانه."
        return "لو وافقت: الملف هيتنقل من مكانه لمكان تاني."
    if tool == "delete_file":
        return (f"لو وافقت: «{path}» هيتشال نهائي." if path
                else "لو وافقت: الملف هيتشال نهائي.")
    if tool == "send_email":
        to = a.get("to") or a.get("to_addresses") or a.get("recipient") or ""
        if isinstance(to, (list, tuple)):
            to = ", ".join(str(x) for x in to)
        return (f"لو وافقت: البريد هيتبعت فعلاً لـ{to}." if to
                else "لو وافقت: البريد هيتبعت فعلاً من حسابك.")
    if tool in {"run_python", "restricted_python", "sandbox_run", "shell"}:
        return "لو وافقت: الكود هيتنفذ على الجهاز بأثر حقيقي."
    if tool in {"calendar_add", "calendar_delete"}:
        return "لو وافقت: التقويم هيتغيّر فعلاً."
    return (f"لو وافقت: الأداة {tool} هتتنفذ بأثر على الملفات/الجهاز، "
            "ومش هينفع ترجع فيها بعد كده.")


def mode_of(cfg) -> str:
    m = str(getattr(cfg, "approval_mode", DEFAULT_MODE) or DEFAULT_MODE).lower()
    return m if m in MODES else DEFAULT_MODE


def set_approval_mode(cfg, value: str, *, actor: str) -> str:
    """تغيير approval_mode بإعداد المالك بس. المسارات التانية مرفوضة."""
    if actor != "owner":
        raise PermissionError(
            "approval_mode يتغيّر بإعداد المالك فقط، مش بأمر أداة ولا بمحتوى.")
    v = str(value or "").lower()
    if v not in MODES:
        raise ValueError(f"approval_mode غير معروف: {value!r}. المتاح: {', '.join(sorted(MODES))}")
    cfg.approval_mode = v
    return v


def _shell_command(args) -> str:
    if isinstance(args, dict):
        return str(args.get("command") or args.get("cmd") or "").strip()
    return str(args or "").strip()


def shell_is_read_only(args) -> bool:
    cmd = _shell_command(args)
    if not cmd:
        return False
    # أي حاجة فيها إعادة توجيه أو تسلسل أو استبدال = مش قراءة-فقط
    for bad in ("|", ">", "<", ";", "&&", "||", "`", "$(", "&"):
        if bad in cmd:
            return False
    parts = cmd.split()
    if not parts:
        return False
    exe = parts[0].replace(".exe", "").lower()
    if exe not in READ_ONLY_SHELL:
        return False
    # sed/awk ممكن يكتبوا بالـ-i، فبنستثنيهم لو الأوامر فيها تعديل
    if exe == "sed" and any(p == "-i" or p.startswith("-i") for p in parts[1:]):
        return False
    if exe == "awk" and any(">" in p for p in parts[1:]):
        return False
    return True


def _http_method(args) -> str:
    if isinstance(args, dict):
        return str(args.get("method") or "GET").strip().upper()
    return "GET"


def classify(tool: str, args=None, *, read_only: bool = False,
             sensitive: bool = False, needs_approval: bool = False) -> str:
    """LOW أو ASK للفعل ده بالذات. فشل مغلق: أي حالة مش مفهومة = ASK."""
    # 1) البوابة القائمة أولًا — ما بتتخفّضش أبدًا
    if sensitive or needs_approval:
        return ASK
    if tool in ALWAYS_APPROVAL:
        return ASK
    # 2) shell: قراءة-فقط من قائمة صريحة بس
    if tool == "shell":
        return LOW if shell_is_read_only(args) else ASK
    # 3) كتابة/تعديل: ASK دايمًا، جديد أو قائم ما بيفرقش
    if tool in CONDITIONAL_APPROVAL:
        return ASK
    # 4) الويب: fetch (GET) قراءة، وأي طلب HTTP تاني ASK
    if tool in {"web_fetch", "deep_research"}:
        return LOW
    if tool == "http_request":
        return LOW if _http_method(args) == "GET" else ASK
    # 5) أدوات القراءة المعروفة
    if tool in READ_ONLY:
        return LOW
    # 6) غير معروف = ASK
    return ASK


def needs_human(tool: str, args=None, *, read_only: bool = False,
                sensitive: bool = False, needs_approval: bool = False,
                mode: str = DEFAULT_MODE) -> bool:
    """هل الفعل ده محتاج إذن عمرو تحت الوضع الحالي؟"""
    if mode == "strict":
        return True
    return classify(tool, args, read_only=read_only, sensitive=sensitive,
                    needs_approval=needs_approval) != LOW
