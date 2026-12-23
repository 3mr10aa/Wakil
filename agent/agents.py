"""Dynamic agent registry: built-in specialists plus user-defined ones (SQLite).

A profile is only a *tool allowlist + a role prompt*. Defining a profile cannot
grant a tool that does not exist, and it cannot bypass approvals: the allowlist is
intersected with the real registry and the approval gate runs per call anyway.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
# Tools that let one agent spawn or reshape other agents; never grantable.
FORBIDDEN_FOR_PROFILES = {"mission_run", "subagent_run", "agent_define"}

_READ_CORE = {"recall", "read_file", "list_files", "search_files", "glob_files",
              "grep_files", "doc_read", "calculator"}

BUILTIN: dict[str, dict] = {
    "researcher": {
        "desc": "باحث: ويب وذاكرة ومستندات",
        "tools": {"web_search", "web_fetch", "deep_research", "recall",
                  "read_file", "search_files", "doc_read", "list_files"}},
    "coder": {
        "desc": "مبرمج: ملفات وكود بموافقة",
        "tools": {"read_file", "write_file", "search_files", "list_files", "grep_files",
                  "shell", "run_python", "restricted_python", "sandbox_run", "recall"}},
    "organizer": {
        "desc": "منظّم: مهام وتقويم وتذكيرات وملفات",
        "tools": {"add_task", "list_tasks", "complete_task", "add_reminder",
                  "due_reminders", "calendar_add", "calendar_upcoming",
                  "organize_plan", "list_files", "recall", "remember"}},
    "comms": {
        "desc": "تواصل: بريد وتقويم (الإرسال بموافقة عمرو)",
        "tools": {"email_search", "email_read", "send_email",
                  "calendar_upcoming", "recall"}},
    # --- UAA 1.1 specialists -------------------------------------------------
    "analyst": {
        "desc": "محلل بيانات: قراءة ملفات وجداول وحسابات وتلخيص إحصائي",
        "tools": _READ_CORE | {"data_profile", "convert_document", "read_document",
                               "run_python", "restricted_python", "write_file", "doc_write"}},
    "writer": {
        "desc": "كاتب: صياغة مستندات وتقارير وحفظها كملفات",
        "tools": _READ_CORE | {"web_search", "web_fetch", "doc_write", "write_file",
                               "convert_document"}},
    "operator": {
        "desc": "مشغّل جهاز: معلومات النظام والنوافذ والتشخيص والصحة",
        "tools": {"system_info", "health_check", "computer_windows", "clipboard_get",
                  "computer_screenshot", "vision_describe", "list_files", "read_file",
                  "shell", "provider_stats"}},
    "web_operator": {
        "desc": "مشغّل ويب: تصفح وقراءة صفحات وتفاعل بموافقة، وطلبات API",
        "tools": {"browser_open", "browser_extract", "browser_snapshot",
                  "browser_screenshot", "browser_click_index", "browser_click",
                  "browser_type", "browser_submit", "web_fetch", "web_search",
                  "http_request", "download_file", "recall"}},
    "generalist": {
        "desc": "عام: كل أدوات القراءة الآمنة",
        "tools": "READ_ONLY"},   # resolved at runtime from registry.READ_ONLY
    "universal": {
        "desc": "شامل: أي أداة متاحة عند مستوى الاستقلال (الحساس لسه بموافقة)",
        "tools": "ALL"},         # resolved at runtime; autonomy level trims it
}


class AgentError(ValueError):
    pass


class AgentRegistry:
    def __init__(self, path: str | Path, known_tools=lambda: set()):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=20, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.known_tools = known_tools
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS agent_profiles(
          name TEXT PRIMARY KEY, description TEXT NOT NULL, tools TEXT NOT NULL,
          instructions TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
          runs INTEGER NOT NULL DEFAULT 0, successes INTEGER NOT NULL DEFAULT 0,
          failures INTEGER NOT NULL DEFAULT 0, last_error TEXT);
        """)
        self.db.commit()

    # -- lookup ------------------------------------------------------------
    def _builtin_tools(self, name: str) -> set[str]:
        spec = BUILTIN[name]["tools"]
        if spec == "READ_ONLY":
            from .registry import READ_ONLY
            return set(READ_ONLY) & (set(self.known_tools()) or set(READ_ONLY))
        if spec == "ALL":
            return set(self.known_tools()) - FORBIDDEN_FOR_PROFILES
        return set(spec)

    def names(self) -> list[str]:
        with self.lock:
            custom = [r["name"] for r in self.db.execute("SELECT name FROM agent_profiles ORDER BY name")]
        return list(BUILTIN) + [n for n in custom if n not in BUILTIN]

    def get(self, name: str) -> dict | None:
        name = (name or "").strip()
        if name in BUILTIN:
            return {"name": name, "desc": BUILTIN[name]["desc"], "builtin": True,
                    "tools": self._builtin_tools(name), "instructions": ""}
        with self.lock:
            row = self.db.execute("SELECT * FROM agent_profiles WHERE name=?", (name,)).fetchone()
        if not row:
            return None
        return {"name": row["name"], "desc": row["description"], "builtin": False,
                "tools": set(json.loads(row["tools"])), "instructions": row["instructions"]}

    def list(self) -> list[dict]:
        out = []
        for name in self.names():
            spec = self.get(name)
            stats = self.stats(name)
            out.append({"name": name, "desc": spec["desc"], "builtin": spec["builtin"],
                        "tools": sorted(spec["tools"]), **stats})
        return out

    # -- definition --------------------------------------------------------
    def define(self, name: str, desc: str, tools: list[str], instructions: str = "") -> dict:
        name = (name or "").strip().lower()
        if not NAME_RE.match(name):
            raise AgentError("اسم الوكيل لازم يبدأ بحرف إنجليزي صغير ويحتوي a-z و0-9 و_ فقط (2–32).")
        if name in BUILTIN:
            raise AgentError(f"{name} اسم وكيل مدمج ولا يمكن استبداله.")
        desc = (desc or "").strip()[:200]
        if not desc:
            raise AgentError("وصف الوكيل مطلوب.")
        if len(instructions or "") > 2000:
            raise AgentError("تعليمات الوكيل أطول من 2000 حرف.")
        asked = {str(t).strip() for t in tools if str(t).strip()}
        if not asked:
            raise AgentError("لازم تحدد أداة واحدة على الأقل.")
        banned = asked & FORBIDDEN_FOR_PROFILES
        if banned:
            raise AgentError("أدوات ممنوعة على الوكلاء المخصصين: " + ", ".join(sorted(banned)))
        known = set(self.known_tools())
        unknown = asked - known if known else set()
        if unknown:
            raise AgentError("أدوات غير موجودة: " + ", ".join(sorted(unknown)))
        with self.lock:
            self.db.execute(
                "INSERT INTO agent_profiles(name,description,tools,instructions,created_at) "
                "VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET description=excluded.description,"
                "tools=excluded.tools,instructions=excluded.instructions",
                (name, desc, json.dumps(sorted(asked)), instructions or "", time.time()))
            self.db.commit()
        return self.get(name)

    def remove(self, name: str) -> bool:
        if name in BUILTIN:
            raise AgentError("الوكلاء المدمجون لا يُحذفون.")
        with self.lock:
            cur = self.db.execute("DELETE FROM agent_profiles WHERE name=?", (name,))
            self.db.commit()
            return cur.rowcount > 0

    # -- telemetry ---------------------------------------------------------
    def record(self, name: str, ok: bool, error: str = "") -> None:
        # Built-ins are tracked in the same table lazily (stats only).
        with self.lock:
            row = self.db.execute("SELECT 1 FROM agent_profiles WHERE name=?", (name,)).fetchone()
            if not row:
                self.db.execute(
                    "INSERT INTO agent_profiles(name,description,tools,instructions,created_at) "
                    "VALUES (?,?,?,?,?)", (name, "(builtin-stats)", "[]", "", time.time()))
            self.db.execute(
                "UPDATE agent_profiles SET runs=runs+1, successes=successes+?, failures=failures+?,"
                " last_error=? WHERE name=?",
                (1 if ok else 0, 0 if ok else 1, None if ok else error[:300], name))
            self.db.commit()

    def stats(self, name: str) -> dict:
        with self.lock:
            row = self.db.execute("SELECT runs,successes,failures,last_error FROM agent_profiles WHERE name=?",
                                  (name,)).fetchone()
        return dict(row) if row else {"runs": 0, "successes": 0, "failures": 0, "last_error": None}

    def close(self) -> None:
        with self.lock:
            self.db.close()
