"""خريطة القدرات المضغوطة: أقل من ٢٠٠ توكن، ثابتة بالبايت.

الموديل بيشوف الجدول ده بس في البادئة الثابتة. التفصيل (مخططات الأدوات
الكاملة) بيتحسب من `router()` — ١–٣ قدرات حسب كلام المستخدم — وبيتبعت في
آخر الرسالة، فالكاش بيقعد على البادئة وما بيتكسرش.

الجدول مشروح بلا نثر ولا أمثلة ولا مجاملة: صف لكل قدرة، اسم واحد، والوسائط.
لو المستخدم كتب `use: web` صريح، بنفتح القدرة دي بالظبط.
"""
from __future__ import annotations

import re

#: الجدول اللي بيتحط في البادئة الثابتة. سقفه ٢٠٠ توكن (مقاس في build/prompt_layers_check.py).
CAP_MAP = """| cap | one-word | arg |
|---|---|---|
| file.read | read | path |
| file.write | write | path,text |
| file.move | mv | from,to |
| shell | run | cmd |
| web | search | q |
| net | fetch | url |
| browser | browse | url,do |
| mail | mail | to,subject,body |
| cal | cal | when,what |
| task | task | what |
| memory | note | text |
| screen | look | - |
| voice | speak | text |
| doc | convert | file,to |
| self | selfdev | change |
| mcp | mcp | tool,args |"""

#: قدرة ← (أدواتها الحقيقية، كلمات مفتاحية عربي/إنجليزي)
CAPS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "file.read": (("read_file", "doc_read", "read_document", "glob_files",
                   "search_files", "grep_files"),
                  ("اقرا", "قراءة", "افتح الملف", "read file", "ملف", "مجلد", "folder")),
    "file.write": (("write_file", "doc_write"),
                   ("اكتب ملف", "احفظ الملف", "انشئ ملف", "write file", "save file",
                   "create file")),
    "file.move": (("move_file", "delete_file", "organize_files"),
                  ("انقل", "حذف", "امسح", "رتب", "move", "delete", "organize")),
    "shell": (("shell", "run_python", "restricted_python", "sandbox_run", "eval_run"),
              ("شغل", "نفذ", "امر", "run", "shell", "python", "command", "سكربت")),
    "web": (("web_search", "web_fetch"),
            ("بحث", "دور", "ابحث", "جوجل", "اخبار", "سعر", "طقس", "search", "news",
             "google", "web")),
    "net": (("download_file", "http_request", "deep_research"),
            ("نزل", "تحميل", "رابط", "download", "http", "بحث معمق", "research")),
    "browser": (("browser_open", "browser_click", "browser_type", "browser_submit",
                 "browser_extract", "browser_screenshot", "browser_snapshot",
                 "browser_click_index"),
                ("موقع", "متصفح", "افتح الرابط", "browser", "website", "url", "لينك")),
    "mail": (("send_email", "email_read", "email_search", "list_drafts"),
             ("ايميل", "بريد", "رسالة", "email", "mail", "inbox")),
    "cal": (("calendar_add", "calendar_upcoming", "calendar_delete", "add_reminder",
             "due_reminders"),
            ("ميعاد", "موعد", "كالندر", "تقويم", "تذكير", "calendar", "remind", "meeting")),
    "task": (("add_task", "list_tasks", "complete_task", "schedule_job", "list_jobs",
              "cancel_job", "mission_run", "mission_status"),
             ("مهمة", "مهام", "خطة", "جدول", "task", "job", "mission", "plan")),
    "memory": (("remember", "recall", "forget_fact", "restore_fact", "memory_provenance"),
               ("افتكر", "تذكر", "ذاكرة", "معلومة", "remember", "recall", "memory")),
    "screen": (("computer_screenshot", "computer_windows", "computer_open_app",
                "vision_describe"),
               ("شاشة", "صورة", "افتح برنامج", "screen", "screenshot", "app", "window")),
    "voice": (("speak",), ("اتكلم", "صوت", "اقرا بصوت", "speak", "voice")),
    "doc": (("convert_document", "prepare_files", "prepare_order", "prepare_booking"),
            ("حول", "convert", "pdf", "احجز", "booking", "order")),
    "self": (("selfdev_propose", "selfdev_apply", "selfdev_undo", "selfdev_history",
              "health_check", "system_info"),
             ("طور", "صلح نفسك", "صحة", "حالة", "selfdev", "health", "system")),
    "mcp": (("mcp_call", "mcp_list", "mcp_list_tools", "mcp_register"),
            ("mcp", "سيرفر", "server", "tool")),
}

#: قدرات بتتفتح لو مفيش أي مطابقة — محادثة عادية محتاجة بس ذاكرة وبحث.
DEFAULT_CAPS = ("memory", "web")

#: أقصى عدد قدرات في الطلب الواحد (سقف أمرو: ١–٣).
MAX_CAPS = 3


_AR = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"})


def _norm(text: str) -> str:
    """توحيد الهمزات والألف المقصورة: «اقرأ» و«اقرا» كلمة واحدة للبحث."""
    import re as _re
    text = (text or "").translate(_AR)
    return _re.sub(r"[\u064B-\u0652]", "", text).lower()


def explicit(text: str) -> list[str]:
    """`use: web` أو `استخدم: mail` في كلام المستخدم."""
    found = []
    for match in re.finditer(r"(?:use|استخدم|استعمل)\s*[:：]\s*([a-z_.]+)", text or "", re.I):
        name = match.group(1).lower()
        for cap in CAPS:
            if cap == name or cap.split(".")[0] == name:
                found.append(cap)
    return found


def router(text: str, limit: int = MAX_CAPS) -> list[str]:
    """قدرات ذات صلة: الصريح أولاً، وبعده أعلى تطابق كلمات مفتاحية."""
    hay = _norm(text)
    picked = [c for c in explicit(hay) if c in CAPS]
    scored: list[tuple[int, str]] = []
    for cap, (_, words) in CAPS.items():
        if cap in picked:
            continue
        hits = sum(1 for w in words if w and _norm(w) in hay)
        if hits:
            scored.append((hits, cap))
    scored.sort(key=lambda x: (-x[0], x[1]))
    for _, cap in scored:
        if len(picked) >= limit:
            break
        picked.append(cap)
    if not picked:
        # «مرحبا» مش طلب: من غير أدوات، الموديل يرد كلام. الأدوات بتفتح لما
        # يكون في كلام يستاهل (فعل/اسم قدرة) أو رسالة أطول من تحية.
        if len((text or "").split()) <= 3:
            return []
        picked = list(DEFAULT_CAPS)
    return picked[:limit]


def expand(caps: list[str]) -> list[str]:
    """أسماء الأدوات الحقيقية للقدرات دي، بلا تكرار."""
    out: list[str] = []
    for cap in caps:
        for tool in CAPS.get(cap, ((), ()))[0]:
            if tool not in out:
                out.append(tool)
    return out
