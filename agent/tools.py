"""Real tools. Files are confined to allowed workspace dirs; shell is allowlisted.

Phase 2: real Playwright browser, IMAP/SMTP email, local calendar.
Sensitive actions (submit/send/delete) pass the approval gate in loop.py.
"""
from __future__ import annotations

import ast
import html
import inspect
import json
import math
import os
import platform
import re
import shlex
import shutil
import subprocess
import getpass
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .browser_tools import Browser, BrowserUnavailable
from .calendar_store import Calendar
from .config import Config
from .email_tools import EmailTools, EmailUnavailable
from .memory import Memory
from .security import UnsafeTarget, validate_remote_url
from . import complete as C


class ToolError(RuntimeError):
    """Tool failure. ``compensated`` = effect rolled back (journal marks
    the action compensated); ``uncertain`` = effect may have happened
    (journal marks uncertain and never auto-retries)."""
    compensated = False
    uncertain = False
    evidence = ""


class Tools:
    def __init__(self, cfg: Config, memory: Memory, calendar: Calendar | None = None,
                 browser: Browser | None = None, email_tools: EmailTools | None = None):
        self.cfg = cfg
        self.memory = memory
        self._owns_calendar = calendar is None
        self.calendar = calendar or Calendar(cfg.data_dir / "calendar.db")
        self.browser = browser or Browser(cfg.data_dir / "browser-profile",
                                          headless=cfg.browser_headless,
                                          allow_private_network=cfg.allow_private_network_access)
        self.email_tools = email_tools or EmailTools()
        self.registry = {
            "list_files": self.list_files,
            "read_file": self.read_file,
            "write_file": self.write_file,
            "delete_file": self.delete_file,
            "move_file": self.move_file,
            "shell": self.shell,
            "web_search": self.web_search,
            "web_fetch": self.web_fetch,
            "download_file": self.download_file,
            "prepare_files": self.prepare_files,
            "convert_document": self.convert_document,
            "remember": self.remember,
            "recall": self.recall,
            "add_reminder": self.add_reminder,
            "due_reminders": self.due_reminders,
            "add_task": self.add_task,
            "list_tasks": self.list_tasks,
            "complete_task": self.complete_task,
            "system_info": self.system_info,
            "browser_open": self.browser_open,
            "browser_extract": self.browser_extract,
            "browser_click": self.browser_click,
            "browser_type": self.browser_type,
            "browser_submit": self.browser_submit,
            "browser_screenshot": self.browser_screenshot,
            "email_search": self.email_search,
            "email_read": self.email_read,
            "send_email": self.send_email,
            "calendar_add": self.calendar_add,
            "calendar_upcoming": self.calendar_upcoming,
            "calendar_delete": self.calendar_delete,
            "search_files": self.search_files,
            "glob_files": self.glob_files, "calculator": self.calculator,
            "run_python": self.run_python,
            "speak": self.speak, "vision_describe": self.vision_describe,
            "computer_windows": self.computer_windows, "computer_open_app": self.computer_open_app,
            "clipboard_get": self.clipboard_get, "clipboard_set": self.clipboard_set,
            "computer_screenshot": self.computer_screenshot,
            "doc_read": self.doc_read, "read_document": self.doc_read,
            "doc_write": self.doc_write,
            "restricted_python": self.restricted_python,
            # Legacy alias name; it is a restricted subprocess, not a sandbox.
            "sandbox_run": self.sandbox_run, "deep_research": self.deep_research,
            "prepare_order": self.prepare_order, "prepare_booking": self.prepare_booking,
            "list_drafts": self.list_drafts, "organize_plan": self.organize_plan,
            "organize_files": self.organize_files, "backup_agent": self.backup_agent,
            "restore_agent": self.restore_agent, "health_check": self.health_check,
            "mcp_register": self.mcp_register, "mcp_list": self.mcp_list, "mcp_call": self.mcp_call,
            # v0.5
            "forget_fact": self.forget_fact, "memory_provenance": self.memory_provenance,
            "memory_contradictions": self.memory_contradictions,
            "resolve_contradiction": self.resolve_contradiction,
            "list_skills": self.list_skills, "schedule_job": self.schedule_job,
            "list_jobs": self.list_jobs, "cancel_job": self.cancel_job,
            "subagent_run": self.subagent_run, "audit_export": self.audit_export,
            "backup_encrypted": self.backup_encrypted,
            "restore_encrypted": self.restore_encrypted,
            "provider_stats": self.provider_stats, "eval_run": self.eval_run,
            "telegram_status": self.telegram_status, "mcp_list_tools": self.mcp_list_tools,
            "memory_reindex": self.memory_reindex,
            # v1.0.3
            "grep_files": self.grep_files,
            "browser_snapshot": self.browser_snapshot,
            "browser_click_index": self.browser_click_index,
            "restore_fact": self.restore_fact,
            # v1.0.16: تطوير النفس — اقتراح/تطبيق/رجوع/سجل من نفس الدالة.
            "selfdev_propose": self.selfdev_propose,
            "selfdev_apply": self.selfdev_apply,
            "selfdev_undo": self.selfdev_undo,
            "selfdev_history": self.selfdev_history,
            # UAA 1.1: مهمة، وكلاء، ملفات بيانات، وطلب HTTP واحد.
            "mission_run": self.mission_run,
            "mission_status": self.mission_status,
            "agent_define": self.agent_define,
            "agent_list": self.agent_list,
            "http_request": self.http_request,
            "data_profile": self.data_profile,
        }
        self.agent_ref = None  # set by Agent for jobs/subagents/audit/telegram

    TOOL_GUIDANCE = {
        "list_files": ("قائمة ملفات/مجلدات مساحة العمل", '{"path":"."}'),
        "read_file": ("قراءة ملف نصي داخل مساحة العمل", '{"path":"notes.txt"}'),
        "write_file": ("إنشاء/تحديث ملف؛ الكتابة فوق الموجود تتطلب موافقة", '{"path":"notes.txt","content":"النص"}'),
        "delete_file": ("حذف ملف أو مجلد؛ يتطلب موافقة", '{"path":"old.txt"}'),
        "move_file": ("نقل ملف داخل مساحة العمل دون الكتابة فوق وجهة موجودة؛ موافقة", '{"source":"a.txt","destination":"b.txt"}'),
        "shell": ("تشغيل أمر واحد من قائمة السماح؛ بدون pipe أو chaining", '{"command":"git status"}'),
        "web_search": ("بحث على الويب عن أي معلومة حالية أو متغيرة: الأخبار، الطقس، "
                       "الأسعار، نتائج المباريات، الترتيب، المواعيد، وأي سؤال "
                       "«دلوقتي/آخر/أحدث». استخدمها بدل الرفض أو اقتراح محركات بحث "
                       "على المستخدم", '{"query":"سؤال البحث","limit":5}'),
        "web_fetch": ("جلب نص صفحة HTTP(S) عامة؛ الوجهات المحلية محظورة افتراضياً", '{"url":"https://example.com"}'),
        "download_file": ("تنزيل ملف من رابط HTTP(S) إلى مساحة العمل، مع البصمة والحجم والنوع. "
                          "لو عارف البصمة أو الحجم المتوقع، ابعتهما عشان يتحقق قبل ما يسلّم",
                          '{"url":"https://example.com/file.pdf","expect_sha256":"…","expect_bytes":0}'),
        "prepare_files": ("تجهيز ملفات: zip لعدة ملفات، أو دمج ملفات نصية في ملف واحد",
                          '{"mode":"zip","inputs":["a.txt","b.txt"],"output":"bundle.zip"}'),
        "convert_document": ("تحويل مستند: PDF/DOCX/XLSX إلى نص أو CSV، وصور إلى صيغة تانية. "
                             "التحويل إلى PDF مرفوض بالسبب لحد ما نختار محوّل",
                             '{"source":"report.pdf","target":"txt"}'),
        "remember": ("حفظ معلومة في الذاكرة مع مصدرها", '{"text":"معلومة","source":"user"}'),
        "recall": ("استرجاع حقائق من الذاكرة", '{"query":"المشروع"}'),
        "add_reminder": ("إنشاء تذكير؛ الدقائق من الآن", '{"text":"اتصل بالمهندس","minutes_from_now":60}'),
        "due_reminders": ("عرض التذكيرات المستحقة الآن", '{}'),
        "add_task": ("إضافة مهمة إلى قائمة المهام", '{"text":"راجع الملف"}'),
        "list_tasks": ("عرض المهام المفتوحة", '{}'),
        "complete_task": ("إغلاق مهمة بمعرّفها", '{"task_id":1}'),
        "system_info": ("معلومات عامة عن النظام المضيف", '{}'),
        "browser_open": ("فتح صفحة في المتصفح الحقيقي الاختياري", '{"url":"https://example.com"}'),
        "browser_extract": ("قراءة نص من الصفحة الحالية", '{"selector":"body","limit":8000}'),
        "browser_click": ("النقر على عنصر؛ يحتاج موافقة صريحة", '{"selector":"button.next"}'),
        "browser_type": ("ملء حقل دون إرسال النموذج؛ يحتاج موافقة صريحة", '{"selector":"#search","text":"كلمة البحث"}'),
        "browser_submit": ("إرسال/تأكيد نموذج؛ يحتاج موافقة صريحة", '{"selector":"button.submit"}'),
        "browser_screenshot": ("حفظ لقطة شاشة داخل مساحة العمل", '{}'),
        "email_search": ("البحث في البريد بعد ضبط IMAP", '{"query":"invoice"}'),
        "email_read": ("قراءة رسالة عبر معرّفها", '{"message_id":"123"}'),
        "send_email": ("إرسال بريد؛ يحتاج موافقة صريحة", '{"to":"name@example.com","subject":"عنوان","body":"النص"}'),
        "calendar_add": ("إضافة موعد؛ starts_at توقيت Unix بالثواني", '{"title":"اجتماع","starts_at":1797700000,"duration_minutes":60,"location":"المكتب"}'),
        "calendar_upcoming": ("عرض مواعيد الأيام القادمة", '{"days":7}'),
        "calendar_delete": ("حذف موعد؛ يحتاج موافقة صريحة", '{"event_id":1}'),
        "search_files": ("البحث داخل الملفات النصية في مساحة العمل", '{"query":"TODO","path":"."}'),
        "glob_files": ("مطابقة ملفات بنمط داخل مساحة العمل", '{"pattern":"**/*.py","path":"."}'),
        "calculator": ("حاسبة آمنة AST بلا تنفيذ كود", '{"expression":"(12.5*4)+sqrt(81)"}'),
        "run_python": ("تشغيل Python اختياري؛ معطّل افتراضياً ويحتاج موافقة بعد تفعيله", '{"code":"print(1 + 1)"}'),
        "speak": ("رد صوتي Piper محلي أو نطق متصفح", '{"text":"أهلاً"}'),
        "vision_describe": ("فهم صورة/لقطة بموديل رؤية", '{"path":"shot.png","prompt":"صِف"}'),
        "computer_windows": ("نوافذ ويندوز المفتوحة", '{}'),
        "computer_open_app": ("فتح تطبيق ويندوز؛ موافقة", '{"name":"notepad"}'),
        "clipboard_get": ("قراءة الحافظة", '{}'),
        "clipboard_set": ("كتابة الحافظة؛ موافقة", '{"text":"نص"}'),
        "computer_screenshot": ("لقطة شاشة ويندوز", '{}'),
        "doc_read": ("قراءة PDF/Word/Excel/CSV", '{"path":"a.docx"}'),
        "doc_write": ("كتابة Word/Excel/CSV/نص؛ الكتابة فوق مستند موجود تتطلب موافقة", '{"path":"a.xlsx","content":"a,b"}'),
        "restricted_python": ("تنفيذ Python في عملية فرعية مقيدة (restricted subprocess) — ليست sandbox ولا عزل نظام تشغيل؛ معطّل افتراضياً ويحتاج موافقة", '{"code":"print(2)"}'),
        "sandbox_run": ("اسم قديم (alias) لـ restricted_python: عملية فرعية مقيدة، ليست sandbox؛ موافقة", '{"code":"print(2)"}'),
        "deep_research": ("بحث عميق متعدد المصادر بإحالات", '{"query":"موضوع"}'),
        "prepare_order": ("تحضير طلب شراء بلا دفع", '{"title":"طلب","details":"بنود","total":100}'),
        "prepare_booking": ("تحضير حجز بلا دفع", '{"title":"فندق","details":"تفاصيل","total":1000}'),
        "list_drafts": ("مسودات الشراء/الحجز", '{}'),
        "organize_plan": ("خطة تنظيم ملفات", '{"path":"."}'),
        "organize_files": ("تنفيذ تنظيم ملفات؛ موافقة", '{"path":"."}'),
        "backup_agent": ("نسخة احتياطية ذاكرة وإعدادات مع manifest SHA-256؛ موافقة", '{}'),
        "restore_agent": ("تجهيز استعادة نسخة مرحلياً بعد التحقق من الهاشات؛ تُطبق بعد إيقاف الخادم؛ موافقة", '{"path":"backups/backup.zip"}'),
        "health_check": ("فحص صحة الوكيل", '{}'),
        "mcp_register": ("تسجيل خادم MCP؛ موافقة", '{"name":"x","command":"python server.py"}'),
        "mcp_list": ("خوادم MCP المسجلة", '{}'),
        "mcp_call": ("استدعاء أداة MCP؛ موافقة", '{"name":"x","method":"tools/list"}'),
        "forget_fact": ("نسيان معلومة برقمها؛ موافقة", '{"fact_id":1}'),
        "memory_provenance": ("مصدر معلومة وتاريخها وتناقضاتها", '{"fact_id":1}'),
        "memory_contradictions": ("تناقضات الذاكرة المفتوحة", '{}'),
        "resolve_contradiction": ("حسم تناقض بإبقاء معلومة؛ موافقة", '{"contradiction_id":1,"keep_fact_id":2}'),
        "list_skills": ("المهارات المحملة من مجلد skills", '{}'),
        "schedule_job": ("جدولة مهمة cron بتوقيت القاهرة", '{"name":"ملخص","cron":"0 8 * * *","prompt":"اعمل ملخص اليوم"}'),
        "list_jobs": ("المهام المجدولة", '{}'),
        "cancel_job": ("إيقاف مهمة مجدولة؛ موافقة", '{"job_id":1}'),
        "subagent_run": ("وكيل فرعي متخصص؛ موافقة", '{"profile":"researcher","task":"ابحث عن كذا"}'),
        "audit_export": ("تصدير سجل تدقيق منقّح؛ موافقة", '{}'),
        "backup_encrypted": ("نسخة احتياطية مشفرة بكلمة سر من البيئة؛ موافقة", '{}'),
        "restore_encrypted": ("تجهيز استعادة نسخة مشفرة مرحلياً؛ موافقة", '{"path":"backups/backup.enc"}'),
        "provider_stats": ("إحصاءات المزودين: نجاح وزمن وتكلفة", '{}'),
        "eval_run": ("تشغيل تقييم الوكيل المقاس", '{}'),
        "telegram_status": ("حالة ربط Telegram", '{}'),
        "mcp_list_tools": ("أدوات خادم MCP؛ موافقة لأنه يشغّل كود الخادم", '{"name":"x"}'),
        "memory_reindex": ("إعادة فهرسة تضمينات الذاكرة على دفعات بموديل التضمين الحالي؛ موافقة", '{"batch_size":100}'),
        "grep_files": ("بحث regex داخل ملفات مساحة العمل مع أرقام أسطر", '{"pattern":"TODO|FIXME","path":"."}'),
        "browser_snapshot": ("عناصر الصفحة التفاعلية مرقّمة [1] [2]… للنقر بالرقم", '{}'),
        "browser_click_index": ("النقر على عنصر برقمه من browser_snapshot؛ موافقة", '{"index":1}'),
        "restore_fact": ("استرجاع معلومة محذوفة ناعماً برقمها؛ موافقة", '{"fact_id":1}'),
        "read_document": ("اسم بديل لـ doc_read: قراءة PDF/Word/Excel/CSV", '{"path":"a.pdf"}'),
        "selfdev_propose": ("اقتراح تغيير في التطبيق نفسه (مهارة/تفضيل/سيرفر أدوات/موديل) "
                            "مع الفرق بالحرف؛ ما بيمسّش الحي", '{"kind":"skill_add","name":"research","body":"..."}'),
        "selfdev_apply": ("تطبيق اقتراح معتمد: نسخة معزولة ثم تقييم ثم ترقية؛ "
                          "موافقة بشرية مطلوبة", '{"change_id":"a1b2c3d4e5f6"}'),
        "selfdev_undo": ("رجوع تغيير مطبّق من نسخته؛ موافقة بشرية مطلوبة", '{"change_id":"a1b2c3d4e5f6"}'),
        "selfdev_history": ("سجل محاولات تطوير النفس: الفرق والتقييم والحكم", '{"limit":10}'),
        # v1.0.40: الأدوات الستة دي كانت بتوصل للموديل بوصف «أداة» ووسائط
        # فاضية، يعني مستحيل يناديها صح. الوصف هنا هو عقد الاستدعاء الوحيد
        # اللي الموديل بيشوفه في مسار JSON (الموديلات اللي مش بتدعم tools).
        "mission_run": ("تشغيل مهمة متعددة الخطوات: خطة متوازية بوكلاء متخصصين، دليل لكل خطوة، وحكم. ممنوع جوه مهمة شغالة.",
                        '{"goal":"رتّب ملفات المشروع في مجلدات"}'),
        "mission_status": ("حالة مهمة برقمها، أو قايمة آخر المهام لو مفيش رقم.",
                           '{"mission_id":"mi_..."}'),
        "agent_define": ("تعريف وكيل متخصص باسمه ووصفه والأدوات المسموحة له.",
                         '{"name":"researcher","desc":"باحث","tools":"web_search,web_fetch","instructions":""}'),
        "agent_list": ("قايمة الوكلاء المعرّفين وأدوات كل واحد.", '{}'),
        "http_request": ("طلب HTTP لواجهة برمجية خارجية: method وurl وترويسات وbody. الوجهات الخاصة مرفوضة، ومحتاج موافقة.",
                         '{"method":"GET","url":"https://api.example.com/v1/items","headers_json":"{}","body":""}'),
        "data_profile": ("تحليل ملف بيانات (CSV/JSON): الأعمدة والأنواع والقيم الناقصة قبل أي معالجة.",
                         '{"path":"sales.csv"}'),
    }

    def descriptions(self, only: list[str] | None = None) -> str:
        """وصف الأدوات. `only` بيحدد الأدوات المرسلة فعلاً.

        العيب اللي اتقفل (2026-12-23): ٩٠ أداة = ~٢١١١ توكن في **كل** رسالة،
        قبل أي كلمة رد. مع `only` بنبعت الأدوات ذات الصلة بس (٨ كحد أقصى).
        """
        names = list(self.registry) if only is None else [n for n in only if n in self.registry]
        lines = []
        for name in names:
            description, example = self.TOOL_GUIDANCE.get(name, ("أداة", "{}"))
            lines.append(f"- {name}: {description}. الوسائط: {example}")
        return "\n".join(lines)

    def validate_args(self, tool: str, args: dict) -> None:
        """Reject unknown/nested/oversized arguments before they reach a tool."""
        fn = self.registry.get(tool)
        if fn is None:
            raise ToolError(f"أداة غير معروفة: {tool}")
        params = inspect.signature(fn).parameters
        unknown = set(args) - set(params)
        missing = {name for name, p in params.items()
                   if p.default is inspect.Parameter.empty} - set(args)
        if unknown:
            raise ToolError("وسائط غير معروفة: " + ", ".join(sorted(unknown)))
        if missing:
            raise ToolError("وسائط مطلوبة ناقصة: " + ", ".join(sorted(missing)))
        for key, value in args.items():
            if isinstance(value, (dict, list, tuple, set)):
                raise ToolError(f"الوسيط {key} لازم يكون قيمة بسيطة، مش كائن/قائمة متداخلة.")
            if isinstance(value, str) and len(value) > 100_000:
                raise ToolError(f"الوسيط {key} أكبر من الحد المسموح.")
            if isinstance(value, float) and not math.isfinite(value):
                raise ToolError(f"الوسيط {key} يحتوي رقماً غير صالح.")

    # --- UAA 1.1: مهمة، وكلاء، ملفات بيانات، طلب HTTP -----------------
    def _mission(self):
        agent = self.agent_ref
        if agent is None:
            raise ToolError("طبقة المهمة مش متاحة من غير وكيل.")
        layer = getattr(agent, "_mission_layer", None)
        if layer is None:
            from .mission import MissionLayer
            layer = MissionLayer(agent)
            agent._mission_layer = layer
        return layer

    def mission_run(self, goal: str) -> str:
        goal = str(goal or "").strip()
        if not goal:
            raise ToolError("اكتب الهدف الأول.")
        if getattr(self.agent_ref, "_scope", ("", None))[0]:
            raise ToolError("ممنوع مهمة جوّه مهمة: خلّص المهمة الحالية الأول.")
        out = self._mission().start(goal)
        return json.dumps(out, ensure_ascii=False)[:6000]

    def mission_status(self, mission_id: str = "") -> str:
        layer = self._mission()
        mid = str(mission_id or "").strip()
        out = layer.status(mid) if mid else {"missions": layer.list(20)}
        return json.dumps(out, ensure_ascii=False)[:6000]

    def agent_define(self, name: str, desc: str, tools: str, instructions: str = "") -> str:
        reg = getattr(self, "agents", None)
        if reg is None:
            raise ToolError("سجل الوكلاء مش متاح.")
        names = [x for x in re.split(r"[,\s]+", str(tools or "")) if x]
        spec = reg.define(name, desc, names, instructions)
        return json.dumps({"name": spec["name"], "desc": spec["desc"],
                           "tools": sorted(spec["tools"])}, ensure_ascii=False)

    def agent_list(self) -> str:
        reg = getattr(self, "agents", None)
        if reg is None:
            raise ToolError("سجل الوكلاء مش متاح.")
        return json.dumps({"agents": reg.list()}, ensure_ascii=False)[:8000]

    def http_request(self, method: str, url: str, headers_json: str = "", body: str = "") -> str:
        from .uaa_tools import http_request as _http
        # allow_private مقفول من جوّه الأداة: القناة دي بتخرج بيانات، فالموافقة
        # هي الحماية، والوجهة الخاصة مرفوضة قبلها مهما طلب الموديل.
        return _http(method, url, headers_json, body, allow_private=False)

    def data_profile(self, path: str) -> str:
        from .uaa_tools import data_profile as _profile
        return _profile(self._safe_path(path))

    def close(self) -> None:
        try:
            self.browser.close()
        except Exception:
            pass
        if self._owns_calendar:
            try:
                self.calendar.close()
            except Exception:
                pass

    def capability_status(self) -> dict:
        try:
            import playwright  # noqa: F401
            browser = "package_installed_browser_unverified"
        except ImportError:
            browser = "not_installed"
        return {
            "browser": browser,
            "email": "credentials_present" if os.environ.get("AGENT_EMAIL") and
                     os.environ.get("AGENT_EMAIL_PASSWORD") else "not_configured",
            "calendar": "local_sqlite",
            "memory_search": "hybrid_fts5_plus_embeddings",
            "semantic_memory": getattr(self.memory.embedder, "name", "hash-fallback"),
            "durable_notifications": "sqlite_outbox_with_ack",
            "whatsapp": "not_connected",
            "tts": C.tts_status(self.cfg),
            "python_execution": "enabled_with_approval" if self.cfg.allow_code_execution else "disabled",
            "private_network_access": self.cfg.allow_private_network_access,
            # عدد مش مسارات: مسار مطلق في الحالة بيوصف جهاز عمرو لأي عميل
            # (وللموديل)، وممنوع يظهر في نص الشاشة أصلًا.
            "workspace_dirs": len(self.cfg.workspace_dirs),
        }

    def requires_approval(self, tool: str, args: dict) -> bool:
        """Context-aware safety gate; must match registry policy (§5.2).

        Always-approval tools come from actions.SENSITIVE (browser_type,
        backup/audit/reindex, code execution, ...); write_file/doc_write
        need approval exactly when they would overwrite an existing file.
        """
        from .actions import needs_approval
        if tool in {"run_python", "restricted_python", "sandbox_run"} \
                and not self.cfg.allow_code_execution:
            return False  # explicit disabled error, no useless approval ask
        if needs_approval(tool, args):
            return True
        if tool in {"write_file", "doc_write", "download_file", "prepare_files",
                    "convert_document"}:
            target = str(args.get("path") or args.get("output") or "")
            if not target:
                return False  # the name comes from the response; checked at run time
            try:
                return self._safe_path(target).exists()
            except (ToolError, OSError):
                return True
        return False

    @staticmethod
    def _as_tool_error(exc: Exception) -> ToolError:
        err = ToolError(str(exc))
        err.compensated = bool(getattr(exc, "compensated", False))
        err.uncertain = bool(getattr(exc, "uncertain", False))
        err.evidence = str(getattr(exc, "evidence", ""))
        return err

    # -- path safety ---------------------------------------------------------
    def _safe_path(self, rel: str) -> Path:
        for base in self.cfg.workspace_dirs:
            base_abs = base.resolve()
            candidate = (base_abs / rel).resolve()
            if candidate == base_abs or base_abs in candidate.parents:
                return candidate
        raise ToolError(f"المسار خارج مجلدات العمل المسموحة: {rel}")

    # -- files ---------------------------------------------------------------
    def list_files(self, path: str = ".") -> str:
        p = self._safe_path(path)
        if not p.exists():
            return f"غير موجود: {path}"
        lines = []
        for child in sorted(p.iterdir()):
            kind = "مجلد" if child.is_dir() else f"{child.stat().st_size} بايت"
            lines.append(f"{child.name} ({kind})")
        return "\n".join(lines) or "فارغ"

    def read_file(self, path: str) -> str:
        p = self._safe_path(path)
        if not p.is_file():
            raise ToolError(f"ملف غير موجود: {path}")
        return p.read_text(encoding="utf-8", errors="replace")[:20000]

    def write_file(self, path: str, content: str) -> str:
        """Atomic write with compensation: an existing file is backed up
        first and restored byte-for-byte if the write fails (§4.7)."""
        import hashlib
        p = self._safe_path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        # Re-resolve immediately before writing to reduce symlink/path races.
        p = self._safe_path(path)
        if p.is_symlink():
            raise ToolError(f"رفض الكتابة عبر رابط رمزي: {path}")
        tmp_path = backup_path = None
        try:
            if p.is_file():
                fd, name = tempfile.mkstemp(prefix=".agent-backup-",
                                            dir=str(p.parent))
                os.close(fd)
                backup_path = Path(name)
                shutil.copyfile(p, backup_path)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(p.parent),
                                             prefix=".agent-", suffix=".tmp", delete=False) as tmp:
                tmp.write(content)
                tmp_path = Path(tmp.name)
            digest = hashlib.sha256(tmp_path.read_bytes()).hexdigest()
            tmp_path.replace(p)
            tmp_path = None
        except Exception as exc:
            compensated = False
            if backup_path is not None and backup_path.exists():
                try:
                    shutil.copyfile(backup_path, p)
                    compensated = True
                except OSError:
                    pass
            err = ToolError(
                f"فشلت كتابة {path}: {exc}"
                + (" — تمت استعادة النسخة السابقة (compensation)."
                   if compensated else ""))
            err.compensated = compensated
            err.evidence = f"write_file {path} compensated={compensated}"
            raise err from exc
        finally:
            for q in (tmp_path, backup_path):
                if q is not None:
                    try:
                        q.unlink(missing_ok=True)
                    except OSError:
                        pass
        return f"اتكتب {path} ({len(content)} حرف، sha256={digest[:16]}…)"

    def move_file(self, source: str, destination: str) -> str:
        """Move a file inside the workspace: never overwrite an existing
        destination, verify the hash after the move, and restore from a
        backup copy on any failure (§4.7). Approval-gated."""
        import hashlib
        src = self._safe_path(source)
        dest = self._safe_path(destination)
        if src.is_symlink() or not src.is_file():
            raise ToolError(f"ملف مصدر غير موجود أو رابط رمزي: {source}")
        if dest.exists() or dest.is_symlink():
            raise ToolError(
                f"الوجهة موجودة أصلاً ولن أكتب فوقها: {destination}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest = self._safe_path(destination)
        before = hashlib.sha256(src.read_bytes()).hexdigest()
        fd, name = tempfile.mkstemp(prefix=".agent-backup-",
                                    dir=str(src.parent))
        os.close(fd)
        backup_path = Path(name)
        try:
            shutil.copyfile(src, backup_path)
            shutil.move(str(src), str(dest))
            after = hashlib.sha256(dest.read_bytes()).hexdigest()
            if after != before:
                raise OSError("هاش الملف بعد النقل لا يطابق قبل النقل")
        except Exception as exc:
            compensated = False
            try:
                if backup_path.exists():
                    shutil.copyfile(backup_path, src)
                    if dest.exists():
                        dest.unlink()
                    compensated = hashlib.sha256(
                        src.read_bytes()).hexdigest() == before
            except OSError:
                pass
            err = ToolError(
                f"فشل نقل {source} إلى {destination}: {exc}"
                + (" — تمت استعادة الملف الأصلي (compensation)."
                   if compensated else ""))
            err.compensated = compensated
            err.uncertain = not compensated
            err.evidence = f"move_file {source}->{destination} sha256={before[:16]}"
            raise err from exc
        finally:
            backup_path.unlink(missing_ok=True)
        return (f"اتنقل {source} إلى {destination} "
                f"(sha256={before[:16]}…، تم التحقق بعد النقل)")

    def delete_file(self, path: str) -> str:
        p = self._safe_path(path)
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
        else:
            return f"غير موجود أصلاً: {path}"
        return f"اتحذف {path}"

    # -- shell ---------------------------------------------------------------
    def shell(self, command: str) -> str:
        """Run one allowlisted executable; shell operators and shell=True are forbidden."""
        command = str(command).strip()
        if not command or len(command) > 2000:
            raise ToolError("الأمر فارغ أو أطول من الحد المسموح.")
        if any(token in command for token in (";", "|", "&", ">", "<", "`", "$(", "\n", "\r")):
            raise ToolError("تركيب أوامر متعددة أو معاملات الشِل غير مسموح. ابعت أمراً واحداً فقط.")
        try:
            parts = shlex.split(command, posix=(os.name != "nt"))
        except ValueError as exc:
            raise ToolError(f"صياغة الأمر غير صحيحة: {exc}") from exc
        if not parts:
            raise ToolError("أمر فارغ")
        prog = Path(parts[0]).name.lower().removesuffix(".exe")
        allowed = {a.lower().removesuffix(".exe") for a in self.cfg.shell_allowlist}
        if prog not in allowed:
            raise ToolError(f"الأمر غير مسموح: {prog}. المسموح: {', '.join(self.cfg.shell_allowlist)}")
        if prog in {"python", "python3", "py"} and not self.cfg.allow_code_execution:
            raise ToolError("تشغيل Python من الشِل معطّل افتراضياً. فعّل allow_code_execution بعد مراجعة المخاطر.")

        # Safe built-ins are handled in-process; they are not delegated to cmd.exe.
        if prog == "echo":
            return "exit=0\n" + " ".join(parts[1:])[:8000]
        if prog == "pwd":
            return f"exit=0\n{self.cfg.workspace_dirs[0].resolve()}"
        if prog == "whoami":
            return f"exit=0\n{getpass.getuser()}"
        if prog == "date":
            return f"exit=0\n{time.strftime('%Y-%m-%d %H:%M:%S %z')}"
        if prog == "dir" or prog == "ls":
            return "exit=0\n" + self.list_files(" ".join(parts[1:]) or ".")

        executable = shutil.which(parts[0])
        if not executable:
            raise ToolError(f"البرنامج مش موجود في PATH: {parts[0]}")
        try:
            proc = subprocess.run([executable, *parts[1:]], shell=False,
                                  capture_output=True, text=True, timeout=30,
                                  cwd=str(self.cfg.workspace_dirs[0]),
                                  stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            raise ToolError("الأمر تجاوز مهلة 30 ثانية وتم إيقافه.") from exc
        out = (proc.stdout or "") + (proc.stderr or "")
        return f"exit={proc.returncode}\n{out[:8000]}"

    # -- web -----------------------------------------------------------------
    _SEARCH_ENGINES = {
        "duckduckgo": ("https://html.duckduckgo.com/html/?q={q}",
                       r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>'),
        "bing": ("https://www.bing.com/search?q={q}",
                 r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>'),
        "brave": ("https://search.brave.com/search?q={q}",
                  r'<a[^>]+href="(https?://[^"]+)"[^>]*class="[^"]*result-header[^"]*"[^>]*>(.*?)</a>'),
    }

    def web_search(self, query: str, limit: int = 5,
                   engines: str = "duckduckgo,bing") -> str:
        """Multi-engine search (v1.0.3): merge + dedupe by URL, one
        engine failing never kills the search; sources labelled."""
        limit = max(1, min(int(limit), 20))
        wanted = [e.strip().lower() for e in str(engines).split(",")
                  if e.strip().lower() in self._SEARCH_ENGINES] or ["duckduckgo"]
        seen, lines, errors = set(), [], []
        for engine in wanted:
            url_tpl, pattern = self._SEARCH_ENGINES[engine]
            url = url_tpl.format(q=urllib.parse.quote(query))
            try:
                req = urllib.request.Request(
                    url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    page = resp.read(2_000_000).decode("utf-8", "ignore")
            except Exception as exc:
                errors.append(f"{engine}: {exc}")
                continue
            for href, title in re.findall(pattern, page, re.S):
                href = html.unescape(href)
                if href in seen:
                    continue
                seen.add(href)
                clean = html.unescape(re.sub(r"<[^>]+>", "", title)).strip()
                if clean:
                    lines.append(f"- [{engine}] {clean}\n  {href}")
                if len(lines) >= limit:
                    break
            if len(lines) >= limit:
                break
        if not lines:
            return "لا نتائج" + (f" (أخطاء: {'; '.join(errors)})" if errors else "")
        return "\n".join(lines[:limit])

    def _fetch_with_redirects(self, url: str, open_fn=None, max_redirects: int = 5):
        """Manual redirect loop: every hop re-validated against SSRF rules,
        relative Locations resolved, credentials never forwarded, hop cap."""
        current = validate_remote_url(url, self.cfg.allow_private_network_access)

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None  # surface 3xx to us instead of auto-following

        opener = urllib.request.build_opener(_NoRedirect())
        for _hop in range(max_redirects + 1):
            req = urllib.request.Request(
                current, headers={"User-Agent": "AmrPersonalAgent/0.5"})
            try:
                resp = open_fn(req) if open_fn else opener.open(req, timeout=20)
            except urllib.error.HTTPError as exc:
                if exc.code in (301, 302, 303, 307, 308):
                    location = exc.headers.get("Location", "") if exc.headers else ""
                    if not location:
                        raise ToolError("إعادة توجيه بلا وجهة.")
                    current = validate_remote_url(
                        urllib.parse.urljoin(current, location),
                        self.cfg.allow_private_network_access)
                    continue
                raise ToolError(f"تعذر جلب الصفحة: HTTP {exc.code}") from exc
            except (UnsafeTarget, ToolError):
                raise
            except Exception as exc:
                raise ToolError(f"تعذر جلب الصفحة: {exc}") from exc
            status = getattr(resp, "status", 200) or 200
            if status in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location", "")
                if not location:
                    raise ToolError("إعادة توجيه بلا وجهة.")
                current = validate_remote_url(
                    urllib.parse.urljoin(current, location),
                    self.cfg.allow_private_network_access)
                continue
            return resp, current
        raise ToolError("إعادات توجيه كتيرة جداً — وقفت.")

    def web_fetch(self, url: str) -> str:
        try:
            resp, _final = self._fetch_with_redirects(url)
        except UnsafeTarget as exc:
            raise ToolError(f"تم رفض الوجهة: {exc}") from exc
        with resp:
            if int(resp.headers.get("Content-Length", "0") or 0) > 2_000_000:
                raise ToolError("الصفحة أكبر من الحد المسموح.")
            page = resp.read(2_000_001).decode("utf-8", "ignore")
        if len(page) > 2_000_000:
            raise ToolError("الصفحة أكبر من الحد المسموح.")
        page = re.sub(r"(?is)<(script|style|nav|footer|header).*?</\1>", " ", page)
        text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", page))
        text = re.sub(r"\s+", " ", text).strip()
        return text[:12000]

    # -- downloads and file preparation (v1.0.7) ------------------------------
    _DOWNLOAD_MAX = 50 * 1024 * 1024
    _PREPARE_MAX_FILES = 200
    _PREPARE_MAX_BYTES = 200 * 1024 * 1024

    @staticmethod
    def _name_from_headers(headers, url: str) -> str:
        disposition = ""
        try:
            disposition = headers.get("Content-Disposition", "") or ""
        except Exception:
            disposition = ""
        candidate = ""
        match = re.search(r"filename\*=UTF-8''([^;]+)", disposition, re.I)
        if match:
            candidate = urllib.parse.unquote(match.group(1))
        else:
            match = re.search(r'filename="?([^";]+)"?', disposition, re.I)
            if match:
                candidate = match.group(1)
        if not candidate:
            candidate = urllib.parse.unquote(
                urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
        candidate = "".join(ch for ch in candidate
                            if ch.isprintable() and ch not in '\\/:*?"<>|')
        candidate = candidate.strip(" .") or "download.bin"
        return candidate[:120]

    def download_file(self, url: str, path: str = "",
                      max_mb: int = 50, expect_sha256: str = "",
                      expect_bytes: int = 0) -> str:
        """Fetch a real file into the workspace, with hash and type.

        The URL goes through the same SSRF/redirect validation as web_fetch;
        the body is streamed to a temp file so a huge response cannot fill
        memory, and the size cap is enforced while reading, not after.

        ``expect_sha256``/``expect_bytes``: لما المستخدم يكون عارف الملف اللي
        عايزه (بصمة أو حجم)، بنقارن بعد التنزيل. الملف اللي ما يطابقش بيتشال
        ومش بيتقال عنه «اتنزّل».
        """
        import hashlib as _hashlib
        limit = min(int(max_mb) * 1024 * 1024 if max_mb else self._DOWNLOAD_MAX,
                    self._DOWNLOAD_MAX)
        try:
            resp, final_url = self._fetch_with_redirects(url)
        except UnsafeTarget as exc:
            raise ToolError(f"تم رفض الوجهة: {exc}") from exc
        with resp:
            declared = int(resp.headers.get("Content-Length", "0") or 0)
            if declared > limit:
                raise ToolError(f"الملف أكبر من الحد ({limit // (1024*1024)} ميجا).")
            name = str(path or "").strip() or self._name_from_headers(
                resp.headers, final_url)
            target = self._safe_path(name)
            if target.exists():
                raise ToolError(
                    f"فيه ملف بنفس الاسم ({target.name})؛ حدد مسار مختلف "
                    "أو وافق على الاستبدال.")
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.part")
            digest = _hashlib.sha256()
            size = 0
            try:
                with tmp.open("wb") as fh:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > limit:
                            raise ToolError(
                                f"الملف أكبر من الحد ({limit // (1024*1024)} ميجا).")
                        digest.update(chunk)
                        fh.write(chunk)
                if size == 0:
                    raise ToolError("الملف فاضي.")
                tmp.replace(target)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            ctype = (resp.headers.get("Content-Type", "") or "").split(";")[0]
        actual = digest.hexdigest()
        expected_hash = str(expect_sha256 or "").strip().lower()
        expected_size = int(expect_bytes or 0)
        mismatch = ""
        if expected_size and size != expected_size:
            mismatch = (f"الحجم اللي نزل {size} بايت والمتوقع {expected_size} — "
                        "الملف ده مش اللي طلبته.")
        elif expected_hash and actual != expected_hash:
            mismatch = (f"البصمة اللي نزلت {actual[:16]}… والمتوقعة "
                        f"{expected_hash[:16]}… — الملف ده مش اللي طلبته.")
        if mismatch:
            try:
                target.unlink()
            except OSError:
                pass
            raise ToolError(mismatch + " اتمسح، مفيش ملف اتساب.")
        verified = "\nاتحقق: البصمة/الحجم مطابقين" if (expected_hash or expected_size) else ""
        return (f"اتنزّل: {target}\nالحجم: {size} بايت\nالنوع: {ctype or 'غير معروف'}"
                f"\nsha256: {actual}{verified}\nالمصدر: {final_url}")

    def prepare_files(self, mode: str, inputs: list, output: str = "") -> str:
        """Prepare files we already hold: zip them, or merge text into one.

        Only modes this build can do honestly. Anything needing a converter
        (pdf/docx rendering) is refused with the reason instead of faked.
        """
        import hashlib as _hashlib
        import zipfile as _zipfile
        mode = str(mode or "").strip().lower()
        if not isinstance(inputs, list) or not inputs:
            raise ToolError("لازم تحدد ملفات الإدخال.")
        if len(inputs) > self._PREPARE_MAX_FILES:
            raise ToolError("عدد الملفات أكبر من الحد.")
        paths = [self._safe_path(str(p)) for p in inputs]
        total = 0
        for p in paths:
            if not p.is_file():
                raise ToolError(f"ملف غير موجود: {p.name}")
            total += p.stat().st_size
            if total > self._PREPARE_MAX_BYTES:
                raise ToolError("حجم الملفات أكبر من الحد.")
        if mode == "zip":
            target = self._safe_path(str(output or "bundle.zip"))
            if target.suffix.lower() != ".zip":
                target = target.with_suffix(".zip")
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.part")
            try:
                with _zipfile.ZipFile(tmp, "w", _zipfile.ZIP_DEFLATED) as zf:
                    for p in paths:
                        zf.write(p, arcname=p.name)
                tmp.replace(target)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            digest = _hashlib.sha256(target.read_bytes()).hexdigest()
            return (f"اتجهّز zip: {target}\nعدد الملفات: {len(paths)}"
                    f"\nالحجم: {target.stat().st_size} بايت\nsha256: {digest}")
        if mode in ("merge_text", "merge"):
            target = self._safe_path(str(output or "merged.txt"))
            target.parent.mkdir(parents=True, exist_ok=True)
            parts = []
            for p in paths:
                try:
                    body = p.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    raise ToolError(f"تعذر قراءة {p.name}: {exc}") from exc
                parts.append(f"===== {p.name} =====\n{body.rstrip()}\n")
            text = "\n".join(parts)
            target.write_text(text, encoding="utf-8")
            digest = _hashlib.sha256(text.encode("utf-8")).hexdigest()
            return (f"اتجهّز دمج نصي: {target}\nعدد الملفات: {len(paths)}"
                    f"\nالحجم: {target.stat().st_size} بايت\nsha256: {digest}")
        raise ToolError("الوضع ده مش مدعوم في هذا الإصدار. المدعوم: zip، "
                        "merge_text. تحويل PDF/DOCX محتاج محوّل، وده شغل "
                        "منفصل مش هيتم التظاهر بيه.")

    _IMAGE_TARGETS = {"jpeg": "JPEG", "jpg": "JPEG", "png": "PNG",
                      "webp": "WEBP", "bmp": "BMP", "gif": "GIF"}
    _TEXT_TARGETS = {"txt": ".txt", "md": ".md", "csv": ".csv", "tsv": ".tsv"}

    def convert_document(self, source: str, target: str, output: str = "") -> str:
        """Convert a document we already hold, or refuse with the real reason.

        Real paths: pdf->txt (pypdf), docx->txt/md, xlsx->csv/tsv (stdlib
        readers), image->image (Pillow). Refused on purpose: anything->pdf and
        anything->docx/pptx, because that needs a renderer (reportlab or a
        system LibreOffice/pandoc) and the choice costs installer size - that
        is Amr's call, and a half-rendered file is worse than a refusal.

        The output is written to a temp file, verified by reading it back, and
        only then moved into place, so a failed conversion never leaves a file
        that looks converted.
        """
        src = self._safe_path(str(source or ""))
        if not src.is_file():
            raise ToolError(f"ملف غير موجود: {source}")
        fmt = str(target or "").strip().lower().lstrip(".")
        if not fmt:
            raise ToolError("لازم تحدد الصيغة المطلوبة (target).")
        src_suffix = src.suffix.lower().lstrip(".")
        if fmt in ("pdf", "docx", "pptx", "xlsx"):
            raise ToolError(
                f"التحويل إلى {fmt} محتاج محوّل مستندات (reportlab أو "
                "LibreOffice/pandoc). مش هعمل ملف شكله متحول وهو مش كده؛ "
                "القرار قرار أمرو لأنه بيكبر حجم المثبّت.")
        if fmt == src_suffix and fmt not in self._IMAGE_TARGETS:
            raise ToolError("الصيغة المطلوبة هي نفسها صيغة الملف؛ مفيش حاجة تتحول.")
        target_path = self._safe_path(
            str(output or "") or str(src.with_suffix("." + fmt).name))
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = target_path.with_name(f".{target_path.name}.part")

        def _finish() -> str:
            if not tmp.exists() or tmp.stat().st_size == 0:
                raise ToolError("التحويل أنتج ملفاً فاضياً؛ اترفض.")
            tmp.replace(target_path)
            digest = __import__("hashlib").sha256(
                target_path.read_bytes()).hexdigest()
            return (f"اتحول: {target_path}\nالحجم: "
                    f"{target_path.stat().st_size} بايت\nsha256: {digest}")

        try:
            # ---- images (Pillow) ----
            if fmt in self._IMAGE_TARGETS:
                try:
                    from PIL import Image  # type: ignore
                except Exception as exc:
                    raise ToolError("تحويل الصور يحتاج Pillow: pip install pillow"
                                    f" ({exc.__class__.__name__})") from exc
                with Image.open(src) as img:
                    out_img = img.convert("RGB") if fmt in ("jpeg", "jpg") else img
                    out_img.save(tmp, format=self._IMAGE_TARGETS[fmt])
                with Image.open(tmp) as check:  # read it back before claiming it
                    check.verify()
                return _finish()

            # ---- text-ish targets ----
            if fmt not in self._TEXT_TARGETS:
                raise ToolError(
                    f"الصيغة {fmt} مش مدعومة. المدعوم: txt, md, csv, tsv من "
                    "PDF/DOCX/XLSX/نص، وصور إلى jpeg/png/webp/bmp/gif.")
            if src_suffix == "xlsx" and fmt in ("csv", "tsv"):
                text = self._xlsx_rows(src, delimiter="," if fmt == "csv" else "\t")
            elif src_suffix in ("pdf", "docx", "xlsx"):
                try:
                    text = self.doc_read(str(src))
                except Exception as exc:
                    # A missing reader is a refusal with the install line, not a
                    # crash and not an empty file.
                    raise ToolError(str(exc)) from exc
            elif src_suffix in ("txt", "md", "csv", "tsv", "json", "log"):
                text = src.read_text(encoding="utf-8", errors="replace")
            else:
                raise ToolError(
                    f"مش عارف أستخرج نص من {src_suffix or 'ملف بلا امتداد'}.")
            if not str(text).strip():
                raise ToolError("المستند مفيهوش نص مستخرج؛ مفيش ملف هيتكتب.")
            tmp.write_text(str(text), encoding="utf-8")
            return _finish()
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _xlsx_rows(self, path, delimiter: str = ",") -> str:
        """Real CSV/TSV out of a real workbook: shared strings + inline text."""
        import csv as _csv
        import io as _io
        import xml.etree.ElementTree as _ET
        import zipfile as _zipfile
        with _zipfile.ZipFile(path) as z:
            shared = []
            if "xl/sharedStrings.xml" in z.namelist():
                root = _ET.fromstring(z.read("xl/sharedStrings.xml"))
                for si in root:
                    shared.append("".join(t.text or "" for t in si.iter()
                                          if t.tag.endswith("}t")))
            sheets = sorted(n for n in z.namelist()
                            if n.startswith("xl/worksheets/sheet"))
            if not sheets:
                raise ToolError("الملف مش فيه ورقة عمل.")
            root = _ET.fromstring(z.read(sheets[0]))
        buf = _io.StringIO()
        writer = _csv.writer(buf, delimiter=delimiter)
        for row in root.iter():
            if not row.tag.endswith("}row"):
                continue
            cells = []
            for c in row:
                v = next((e.text for e in c if e.tag.endswith("}v")), "")
                inline = "".join(e.text or "" for e in c.iter()
                                 if e.tag.endswith("}t"))
                if c.get("t") == "s" and v not in (None, ""):
                    cells.append(shared[int(v)] if int(v) < len(shared) else "")
                else:
                    cells.append(inline or v or "")
            writer.writerow(cells)
        return buf.getvalue()

    # -- memory / reminders / tasks -------------------------------------------
    def remember(self, text: str, source: str = "user") -> str:
        fid = self.memory.remember(text, source=source)
        return f"اتحفظت في الذاكرة برقم {fid}: {text}"

    def recall(self, query: str) -> str:
        facts = self.memory.search_facts(query)
        if not facts:
            return "لا شيء في الذاكرة عن هذا"
        return "\n".join(
            f"- [{f['id']}] {f['text']} (مصدر: {f['source']}، "
            f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(f['created_at']))})"
            for f in facts)

    def add_reminder(self, text: str, minutes_from_now: float = 60) -> str:
        due = time.time() + float(minutes_from_now) * 60
        rid = self.memory.add_reminder(text, due)
        return f"تذكير {rid}: {text} في {time.strftime('%Y-%m-%d %H:%M', time.localtime(due))}"

    def due_reminders(self) -> str:
        due = self.memory.due_reminders()
        if not due:
            return "لا تذكيرات مستحقة الآن"
        return "\n".join(f"- [{r['id']}] {r['text']}" for r in due)

    def add_task(self, text: str) -> str:
        return f"مهمة {self.memory.add_task(text)}: {text}"

    def list_tasks(self) -> str:
        tasks = self.memory.list_tasks()
        return "\n".join(f"- [{t['id']}] {t['text']}" for t in tasks) or "لا مهام مفتوحة"

    def complete_task(self, task_id: int) -> str:
        ok = self.memory.complete_task(int(task_id))
        return "تمت" if ok else "مهمة غير موجودة"

    def system_info(self) -> str:
        return (f"النظام: {platform.system()} {platform.release()}\n"
                f"المعالج: {platform.processor() or platform.machine()}\n"
                f"بايثون: {platform.python_version()}\n"
                f"المستخدم: {os.environ.get('USERNAME') or os.environ.get('USER', '')}")

    # -- browser (Phase 2, Playwright) -----------------------------------------
    def browser_open(self, url: str) -> str:
        return self.browser.open(url)

    def browser_extract(self, selector: str = "body") -> str:
        return self.browser.extract(selector)

    def browser_click(self, selector: str) -> str:
        return self.browser.click(selector)

    def browser_type(self, selector: str, text: str) -> str:
        return self.browser.type_text(selector, text)

    def browser_submit(self, selector: str) -> str:
        return self.browser.submit(selector)  # approval-gated

    def browser_screenshot(self) -> str:
        return self.browser.screenshot(self.cfg.workspace_dirs[0] / "screenshots")

    # -- email (Phase 2) ---------------------------------------------------------
    def email_search(self, query: str = "") -> str:
        return self.email_tools.search(query)

    def email_read(self, message_id: str) -> str:
        return self.email_tools.read(message_id)

    def send_email(self, to: str, subject: str, body: str) -> str:
        return self.email_tools.send(to, subject, body)  # approval-gated

    # -- calendar (Phase 2) --------------------------------------------------------
    def calendar_add(self, title: str, starts_at: float,
                     duration_minutes: float = 60, location: str = "") -> str:
        duration_minutes = float(duration_minutes)
        if not math.isfinite(duration_minutes) or not 0 < duration_minutes <= 7 * 24 * 60:
            raise ToolError("مدة الموعد لازم تكون أكبر من صفر وبحد أقصى 7 أيام.")
        ends = float(starts_at) + duration_minutes * 60
        conflicts = self.calendar.conflicts(float(starts_at), ends)
        eid = self.calendar.add(title, float(starts_at), ends, location)
        warn = (" ⚠️ تعارض مع: " + "، ".join(c["title"] for c in conflicts)) if conflicts else ""
        return f"موعد {eid}: {title} في {time.strftime('%Y-%m-%d %H:%M', time.localtime(float(starts_at)))}{warn}"

    def calendar_upcoming(self, days: float = 7) -> str:
        events = self.calendar.upcoming(float(days))
        if not events:
            return "لا مواعيد قريبة"
        return "\n".join(
            f"- [{e['id']}] {e['title']} — "
            f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(e['starts_at']))}"
            + (f" ({e['location']})" if e['location'] else "") for e in events)

    def calendar_delete(self, event_id: int) -> str:
        return "اتحذف الموعد" if self.calendar.delete(int(event_id)) else "موعد غير موجود"

    # -- files/code expanded ---------------------------------------------------------
    def search_files(self, query: str, path: str = ".") -> str:
        base = self._safe_path(path)
        hits = []
        scanned = 0
        for f in base.rglob("*"):
            scanned += 1
            if scanned > 5000:
                break
            if f.is_symlink():
                continue
            try:
                resolved = f.resolve()
                if resolved != base and base not in resolved.parents:
                    continue
            except OSError:
                continue
            if f.is_file() and f.stat().st_size < 2_000_000:
                try:
                    for i, line in enumerate(
                            f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                        if query in line:
                            hits.append(f"{f.relative_to(base)}:{i}: {line.strip()[:160]}")
                            if len(hits) >= 40:
                                return "\n".join(hits)
                except OSError:
                    continue
        return "\n".join(hits) or "لا نتائج"

    def glob_files(self, pattern: str = "**/*", path: str = ".") -> str:
        """Glob inside workspace only; symlinks/escapes skipped, capped."""
        if not pattern or len(pattern) > 200 or pattern.startswith(("/", "\\")) or ".." in pattern.split("/"):
            raise ToolError("نمط glob غير مسموح.")
        base = self._safe_path(path)
        hits = []
        for f in sorted(base.glob(pattern)):
            if len(hits) >= 200:
                break
            if f.is_symlink():
                continue
            try:
                resolved = f.resolve()
            except OSError:
                continue
            if resolved != base and base not in resolved.parents:
                continue
            hits.append(str(f.relative_to(base)) + ("/" if f.is_dir() else ""))
        return "\n".join(hits) or "لا نتائج"

    def calculator(self, expression: str) -> str:
        """Safe AST calculator (merged idea): arithmetic + math fns only."""
        if not expression or len(expression) > 500:
            raise ToolError("تعبير فارغ أو طويل.")
        funcs = {n: getattr(math, n) for n in
                 ("sqrt", "sin", "cos", "tan", "log", "log10", "exp",
                  "floor", "ceil", "fabs", "asin", "acos", "atan")}
        consts = {"pi": math.pi, "e": math.e}
        ops = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
               ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
               ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b,
               ast.Pow: lambda a, b: a ** b}
        def ev(node):
            if isinstance(node, ast.Expression):
                return ev(node.body)
            if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
                return node.value
            if isinstance(node, ast.Name) and node.id in consts:
                return consts[node.id]
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
                v = ev(node.operand)
                return +v if isinstance(node.op, ast.UAdd) else -v
            if isinstance(node, ast.BinOp) and type(node.op) in ops:
                a, b = ev(node.left), ev(node.right)
                if isinstance(node.op, ast.Pow) and (abs(b) > 100 or abs(a) > 1e6):
                    raise ToolError("أسّ أكبر من الحد الآمن.")
                return ops[type(node.op)](a, b)
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id in funcs and not node.keywords):
                return funcs[node.func.id](*[ev(a) for a in node.args])
            raise ToolError("تعبير غير مسموح في الحاسبة.")
        try:
            result = ev(ast.parse(expression, mode="eval"))
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"حساب فشل: {exc}") from exc
        if isinstance(result, float) and result.is_integer():
            result = int(result)
        return f"{expression} = {result}"

    def run_python(self, code: str) -> str:
        if not self.cfg.allow_code_execution:
            raise ToolError(
                "تشغيل Python معطّل افتراضياً لأنه ينفّذ كوداً بصلاحيات مستخدم ويندوز. "
                "فعّل allow_code_execution=true بعد مراجعة المخاطر، وكل تشغيل سيظل محتاج موافقة.")
        from .code_exec import CodeExecError, run_code
        try:
            return run_code(code, self.cfg.workspace_dirs[0] / "restricted", timeout=45,
                            sandbox=getattr(self.cfg, "code_sandbox", "none"),
                            docker_image=getattr(self.cfg, "docker_image", "python:3.12-slim"))
        except CodeExecError as exc:
            raise ToolError(str(exc)) from exc

    # -- v0.4 completeness ---------------------------------------------------
    def _providers(self):
        from .providers import Router
        return Router(self.cfg)

    def specs(self) -> dict:
        from .registry import build_specs
        return build_specs(self)

    def speak(self, text: str) -> str:
        out = self.cfg.workspace_dirs[0] / "voice" / "reply.wav"
        return C.tts_synthesize(self.cfg, text, out)

    def vision_describe(self, path: str, prompt: str = "") -> str:
        return C.vision_describe(self.cfg, self._safe_path(path), prompt, self._providers())

    def computer_windows(self) -> str: return C.computer_windows()
    def computer_open_app(self, name: str) -> str: return C.computer_open_app(name)
    def clipboard_get(self) -> str: return C.clipboard_get()
    def clipboard_set(self, text: str) -> str: return C.clipboard_set(text)

    def computer_screenshot(self) -> str:
        return C.screenshot(self.cfg.workspace_dirs[0] / "screenshots" / "screen.png")

    def doc_read(self, path: str) -> str: return C.doc_read(self._safe_path(path))

    def doc_write(self, path: str, content: str) -> str:
        try:
            return C.doc_write(self._safe_path(path), content)
        except C.CompleteError as exc:
            raise self._as_tool_error(exc) from exc

    def restricted_python(self, code: str) -> str:
        """Restricted subprocess (not a sandbox); off by default (§4.1)."""
        if not self.cfg.allow_code_execution:
            raise ToolError(
                "تنفيذ الكود معطّل افتراضياً: العملية الفرعية المقيدة ليست "
                "sandbox ولا عزل نظام تشغيل، والكود يعمل بصلاحيات المستخدم. "
                "فعّل allow_code_execution=true بعد مراجعة المخاطر، "
                "وكل تشغيل بموافقة.")
        from .code_exec import CodeExecError, run_code
        try:
            return run_code(code, self.cfg.workspace_dirs[0] / "restricted",
                            timeout=20, sandbox=getattr(self.cfg, "code_sandbox", "none"),
                            docker_image=getattr(self.cfg, "docker_image", "python:3.12-slim"))
        except CodeExecError as exc:
            raise ToolError(str(exc)) from exc

    def sandbox_run(self, code: str) -> str:
        """Legacy alias for restricted_python; never was a sandbox."""
        return self.restricted_python(code)

    def deep_research(self, query: str) -> str:
        def search(q, limit=5):
            text = self.web_search(q, limit=limit)
            hits = []
            for line in text.splitlines():
                m = re.search(r"https?://\S+", line)
                if m:
                    hits.append({"title": line[:80], "url": m.group(0).rstrip(").,")})
            return hits
        return C.deep_research(query, search, lambda u: self.web_fetch(u), self._providers())

    def _commerce(self): return C.Commerce(self.cfg.data_dir / "commerce.db")
    def prepare_order(self, title: str, details: str, total: float) -> str:
        return self._commerce().prepare("order", title, details, total)
    def prepare_booking(self, title: str, details: str, total: float) -> str:
        return self._commerce().prepare("booking", title, details, total)
    def list_drafts(self) -> str: return self._commerce().list_drafts()

    def organize_plan(self, path: str = ".") -> str:
        import json as _j
        return _j.dumps(C.organize_plan(self._safe_path(path)), ensure_ascii=False)

    def organize_files(self, path: str = ".") -> str:
        try:
            return C.organize_execute(self._safe_path(path))
        except C.CompleteError as exc:
            raise self._as_tool_error(exc) from exc

    def backup_agent(self) -> str:
        try:
            return C.backup(self.cfg,
                            self.cfg.workspace_dirs[0] / "backups" / "backup.zip")
        except C.CompleteError as exc:
            raise self._as_tool_error(exc) from exc

    def restore_agent(self, path: str) -> str:
        """Stage a verified restore; applied only after server stop."""
        try:
            return C.restore(self.cfg, self._safe_path(path))
        except C.CompleteError as exc:
            raise self._as_tool_error(exc) from exc

    def health_check(self) -> str: return C.health(self.cfg, self.memory)

    def _mcp(self): return C.McpRegistry(self.cfg.data_dir / "mcp-servers.json")
    def mcp_register(self, name: str, command: str) -> str:
        try:
            return self._mcp().register(name, command)
        except C.CompleteError as exc:
            raise self._as_tool_error(exc) from exc
    def mcp_list(self) -> str: return self._mcp().list()
    def mcp_call(self, name: str, method: str, params_json: str = "{}") -> str:
        try:
            return self._mcp().call(name, method, params_json)
        except C.CompleteError as exc:
            raise self._as_tool_error(exc) from exc


    # -- v0.5 tools ------------------------------------------------------------
    def grep_files(self, pattern: str, path: str = ".",
                   ignore_case: bool = False) -> str:
        """Regex grep confined to workspace (v1.0.3), capped, no symlinks."""
        if not pattern or len(pattern) > 300:
            raise ToolError("نمط grep فارغ أو طويل جداً.")
        try:
            rx = re.compile(pattern, re.I if ignore_case else 0)
        except re.error as exc:
            raise ToolError(f"regex غير صالح: {exc}") from exc
        base = self._safe_path(path)
        hits, scanned = [], 0
        for f in sorted(base.rglob("*")):
            scanned += 1
            if scanned > 5000 or len(hits) >= 60:
                break
            if f.is_symlink() or not f.is_file() or f.stat().st_size > 2_000_000:
                continue
            try:
                resolved = f.resolve()
                if resolved != base and base not in resolved.parents:
                    continue
                text = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{f.relative_to(base)}:{i}: {line.strip()[:160]}")
                    if len(hits) >= 60:
                        break
        return "\n".join(hits) or "لا نتائج"

    def browser_snapshot(self) -> str:
        return self.browser.snapshot_numbered()

    def browser_click_index(self, index: int) -> str:
        return self.browser.click_index(int(index))  # approval-gated

    def restore_fact(self, fact_id: int) -> str:
        return ("اتسترجعت المعلومة" if self.memory.restore_fact(int(fact_id))
                else "معلومة غير موجودة أو مش محذوفة")

    def forget_fact(self, fact_id: int) -> str:
        return "اتنسيت" if self.memory.forget(int(fact_id)) else "معلومة غير موجودة"

    def memory_provenance(self, fact_id: int) -> str:
        import json as _j
        prov = self.memory.provenance(int(fact_id))
        return _j.dumps(prov, ensure_ascii=False, default=str) if prov else "معلومة غير موجودة"

    def memory_contradictions(self) -> str:
        rows = self.memory.contradictions()
        if not rows:
            return "لا تناقضات مفتوحة في الذاكرة."
        return "\n".join(
            f"- تناقض {r['id']}: [{r['fact_a']}] {r['text_a']}  ⚔  "
            f"[{r['fact_b']}] {r['text_b']} ({r['reason']})" for r in rows)

    def resolve_contradiction(self, contradiction_id: int, keep_fact_id: int) -> str:
        ok = self.memory.resolve_contradiction(int(contradiction_id), int(keep_fact_id))
        return "اتحسم التناقض" if ok else "تناقض أو معلومة غير صالحة"

    def list_skills(self) -> str:
        from .skills import load_skills
        skills = load_skills(getattr(self.cfg, "skills_dir", "skills"))
        if not skills:
            return "لا مهارات محملة. حط ملفات .md في مجلد skills."
        return "\n".join(f"- {s.name}: {s.description} (أدوات: {', '.join(s.tools) or 'الكل'})"
                         for s in skills)

    def _require_agent(self):
        if self.agent_ref is None:
            raise ToolError("الأداة دي محتاجة سياق الوكيل الكامل.")
        return self.agent_ref

    def schedule_job(self, name: str, cron: str, prompt: str) -> str:
        agent = self._require_agent()
        try:
            job = agent.jobs.add(name, cron, prompt)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(job["next_run"]))
        return f"مهمة مجدولة {job['id']}: {name} — الجاي {when} بتوقيت الجهاز"

    def list_jobs(self) -> str:
        agent = self._require_agent()
        jobs = agent.jobs.list()
        if not jobs:
            return "لا مهام مجدولة."
        return "\n".join(
            f"- [{j['id']}] {j['name']} ({j['cron']}) "
            f"{'شغالة' if j['enabled'] else 'موقوفة'} — الجاي "
            f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(j['next_run']))}"
            for j in jobs)

    def cancel_job(self, job_id: int) -> str:
        agent = self._require_agent()
        return "اتوقفت المهمة" if agent.jobs.cancel(int(job_id)) else "مهمة غير موجودة"

    def subagent_run(self, profile: str, task: str) -> str:
        from .extras import ExtrasError, run_subagent
        agent = self._require_agent()
        try:
            out = run_subagent(agent, profile, task)
        except ExtrasError as exc:
            raise ToolError(str(exc)) from exc
        note = " (فيه موافقة معلقة من الوكيل الفرعي)" if out.get("pending_approval") else ""
        return f"[{profile}] {out['reply']}{note}"

    def audit_export(self) -> str:
        from .extras import audit_export as _export
        agent = self._require_agent()
        return _export(agent, self.cfg.workspace_dirs[0] / "audit" / "audit-export.json")

    def backup_encrypted(self) -> str:
        from .extras import ExtrasError, backup_encrypted as _backup
        try:
            return _backup(self.cfg, self.cfg.workspace_dirs[0] / "backups" / "backup.enc")
        except (ExtrasError, C.CompleteError) as exc:
            raise self._as_tool_error(exc) from exc

    def restore_encrypted(self, path: str) -> str:
        from .extras import ExtrasError, restore_encrypted as _restore
        try:
            return _restore(self.cfg, self._safe_path(path))
        except (ExtrasError, C.CompleteError) as exc:
            raise self._as_tool_error(exc) from exc

    def memory_reindex(self, batch_size: int = 100) -> str:
        """Batched embedding reindex; approval-gated (§5.3)."""
        import json as _j
        result = self.memory.reindex_embeddings(batch_size=int(batch_size))
        return _j.dumps(result, ensure_ascii=False)

    def provider_stats(self) -> str:
        import json as _j
        agent = self._require_agent()
        return _j.dumps(agent.router.stats_snapshot(), ensure_ascii=False, indent=1) \
            or "لا إحصاءات بعد."

    def eval_run(self) -> str:
        from .evals import report_markdown, run_evals
        return report_markdown(run_evals())

    def telegram_status(self) -> str:
        import json as _j
        agent = self._require_agent()
        return _j.dumps(agent.telegram.status(), ensure_ascii=False)

    def mcp_list_tools(self, name: str) -> str:
        try:
            return self._mcp().call(name, "tools/list", "{}")
        except C.CompleteError as exc:
            raise self._as_tool_error(exc) from exc

    # -- v1.0.16: تطوير النفس موصول ------------------------------------------
    # الأربعة كلهم بيدخلوا من SelfDev.run — نفس الدالة اللي الـendpoint
    # وأمر `python -m agent selfdev` بيدخلوا منها. البوابة جوه selfdev.
    def _selfdev(self, action: str, **fields) -> str:
        from .selfdev import SelfDev
        agent = self._require_agent()
        sd = getattr(agent, "selfdev", None)
        if sd is None:
            raise ToolError("ماكينة تطوير النفس مش محمّلة في العملية دي.")
        out = sd.run(action, **fields)
        return SelfDev.render_result(out)

    def selfdev_propose(self, kind: str, name: str = "", body: str = "",
                        key: str = "", value: str = "",
                        provider: str = "", command: str = "") -> str:
        """يسجّل اقتراحًا ويعرض الفرق بالحرف؛ ما بيعملش أي تغيير على الحي."""
        return self._selfdev("propose", kind=kind, name=name, body=body,
                             key=key, value=value, provider=provider,
                             command=command)

    def selfdev_apply(self, change_id: str) -> str:
        """يطبّق تغييرًا مقترحًا — موافقة بشرية مطلوبة، والتجربة على نسخة."""
        return self._selfdev("apply", change_id=change_id)

    def selfdev_undo(self, change_id: str) -> str:
        """يرجّع تغييرًا مطبّقًا من نسخته — موافقة بشرية مطلوبة."""
        return self._selfdev("undo", change_id=change_id)

    def selfdev_history(self, limit: int = 10) -> str:
        """سجل كل محاولات تطوير النفس: الفرق والتقييم والحكم والدليل."""
        return self._selfdev("history", limit=limit)
