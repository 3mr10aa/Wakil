"""Tool registry v0.5: JSON schemas + per-tool policies for every tool.

Policies: category, read_only (idempotency scope), approval level
(none/conditional/always), rate limit per minute. The loop enforces
rate limits; the approval gate stays context-aware in Tools.
"""
from __future__ import annotations

import inspect
import time
from collections import defaultdict, deque

READ_ONLY = {
    "list_files", "read_file", "search_files", "glob_files", "calculator", "web_search", "web_fetch",
    "recall", "due_reminders", "list_tasks", "system_info", "browser_extract",
    "browser_screenshot", "email_search", "email_read", "calendar_upcoming",
    "computer_windows", "clipboard_get", "computer_screenshot", "doc_read",
    "list_drafts", "organize_plan", "health_check", "mcp_list",
    "memory_provenance", "memory_contradictions", "list_skills", "list_jobs",
    "provider_stats", "telegram_status", "vision_describe", "deep_research",
    "browser_open", "speak", "grep_files", "browser_snapshot",
    "read_document",
    # v1.0.16: قراءة الاقتراح وسجل تطوير النفس ما بيمسّوش الحي.
    "selfdev_history", "selfdev_propose",
    # UAA 1.1: قراءة حالة المهمة وقائمة الوكلاء ووصف ملف بيانات — مفيش أثر.
    "mission_status", "agent_list", "data_profile",
}
# Mirrors actions.SENSITIVE for registered tools (§5.2): the policy shown
# here must match the execution gate in Tools.requires_approval.
ALWAYS_APPROVAL = {
    "delete_file", "send_email", "browser_click", "browser_submit",
    "browser_type",
    "calendar_delete", "calendar_add", "schedule_job", "cancel_job",
    "run_python", "restricted_python", "sandbox_run",
    "computer_open_app",
    "clipboard_set", "organize_files", "move_file", "restore_agent",
    "restore_encrypted",
    "mcp_register", "mcp_call", "mcp_list_tools", "forget_fact",
    "resolve_contradiction", "cancel_job", "subagent_run",
    "backup_agent", "backup_encrypted", "audit_export", "memory_reindex",
    "browser_click_index", "restore_fact",
    # v1.0.16: التطبيق والرجوع بيكتبوا على الحي، فقرار بشري مطلوب قبلهم
    # (البوابة كمان جوّه selfdev — الحلقة بتسأل، وselfdev بيتحقق).
    "selfdev_apply", "selfdev_undo",
    # UAA 1.1: مهمة كاملة، تعريف وكيل، وطلب HTTP خارجي = موافقة إلزامية.
    "mission_run", "agent_define", "http_request",
}
# Approval depends on current state (e.g. overwriting an existing file,
# destructive shell command); Tools.requires_approval decides per call.
CONDITIONAL_APPROVAL = {"write_file", "doc_write", "shell"}
CATEGORIES = [
    ("files", ("list_files", "read_file", "write_file", "delete_file",
               "move_file", "search_files", "glob_files", "grep_files", "calculator",
               "organize_plan", "organize_files")),
    ("web", ("web_search", "web_fetch", "deep_research")),
    ("browser", ("browser_open", "browser_extract", "browser_click",
                 "browser_type", "browser_submit", "browser_screenshot",
                 "browser_snapshot", "browser_click_index")),
    ("email", ("email_search", "email_read", "send_email")),
    ("calendar", ("calendar_add", "calendar_upcoming", "calendar_delete")),
    ("memory", ("remember", "recall", "forget_fact", "memory_provenance",
                "memory_contradictions", "resolve_contradiction",
                "restore_fact", "memory_reindex")),
    ("tasks", ("add_reminder", "due_reminders", "add_task", "list_tasks",
               "complete_task", "schedule_job", "list_jobs", "cancel_job")),
    ("computer", ("system_info", "computer_windows", "computer_open_app",
                  "clipboard_get", "clipboard_set", "computer_screenshot",
                  "vision_describe", "speak", "shell")),
    ("documents", ("doc_read", "read_document", "doc_write")),
    ("code", ("run_python", "restricted_python", "sandbox_run")),
    ("commerce", ("prepare_order", "prepare_booking", "list_drafts")),
    ("system", ("backup_agent", "restore_agent", "backup_encrypted",
                "restore_encrypted", "health_check", "audit_export",
                "provider_stats", "eval_run", "telegram_status",
                "selfdev_propose", "selfdev_apply", "selfdev_undo",
                "selfdev_history")),
    ("mcp", ("mcp_register", "mcp_list", "mcp_call", "mcp_list_tools")),
    ("skills", ("list_skills", "subagent_run")),
    ("autonomy", ("mission_run", "mission_status", "agent_define", "agent_list")),
    ("api", ("http_request",)),
    ("data", ("data_profile",)),
]
RATE_LIMITS = {"web_search": 20, "web_fetch": 30, "deep_research": 6,
               "download_file": 20, "prepare_files": 20, "convert_document": 20,
               "send_email": 10, "shell": 30, "run_python": 10,
               "restricted_python": 10, "sandbox_run": 10, "mcp_call": 20,
               "subagent_run": 6, "eval_run": 2, "memory_reindex": 2,
               "backup_agent": 4, "backup_encrypted": 4, "audit_export": 4,
               "selfdev_propose": 10, "selfdev_apply": 5, "selfdev_undo": 5,
               "mission_run": 4, "http_request": 20, "agent_define": 5,
               "data_profile": 10}
_TYPE_MAP = {str: "string", int: "integer", float: "number", bool: "boolean"}
# With `from __future__ import annotations` annotations arrive as strings;
# map those spellings too so schemas carry real JSON types (§5.2).
_TYPE_NAME_MAP = {"str": "string", "int": "integer", "float": "number",
                  "bool": "boolean", "string": "string"}


def _param_type(hints: dict, pname: str, annotation) -> str:
    hint = hints.get(pname)
    if hint in _TYPE_MAP:
        return _TYPE_MAP[hint]
    if isinstance(annotation, str):
        return _TYPE_NAME_MAP.get(annotation.strip().strip("'\""), "string")
    return _TYPE_MAP.get(annotation, "string")


def category_of(name: str) -> str:
    for cat, names in CATEGORIES:
        if name in names:
            return cat
    return "general"


def approval_level(name: str) -> str:
    if name in ALWAYS_APPROVAL:
        return "always"
    if name in READ_ONLY:
        return "none"
    return "conditional"


def build_specs(tools) -> dict[str, dict]:
    import typing
    specs = {}
    for name, fn in tools.registry.items():
        params, required = {}, []
        try:
            hints = typing.get_type_hints(fn)
        except Exception:
            hints = {}
        for pname, param in inspect.signature(fn).parameters.items():
            ptype = _param_type(hints, pname, param.annotation)
            params[pname] = {"type": ptype}
            if param.default is inspect.Parameter.empty:
                required.append(pname)
            elif isinstance(param.default, (str, int, float, bool)):
                params[pname]["default"] = param.default
        description = tools.TOOL_GUIDANCE.get(name, (name,))[0]
        specs[name] = {
            "name": name, "description": description,
            "category": category_of(name),
            "read_only": name in READ_ONLY,
            "approval": approval_level(name),
            "rate_limit_per_min": RATE_LIMITS.get(name, 60),
            "parameters": {"type": "object", "properties": params,
                           "required": required, "additionalProperties": False},
        }
    return specs


def openai_tools(specs: dict[str, dict], allowed: set[str] | None = None) -> list[dict]:
    return [{"type": "function",
             "function": {"name": s["name"], "description": s["description"],
                          "parameters": s["parameters"]}}
            for name, s in sorted(specs.items())
            if allowed is None or name in allowed]


class RateLimiter:
    def __init__(self):
        self._hits: dict[str, deque] = defaultdict(deque)

    def allow(self, tool: str, limit: int, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        q = self._hits[tool]
        while q and q[0] <= now - 60:
            q.popleft()
        if len(q) >= max(1, limit):
            return False
        q.append(now)
        return True
