"""Adaptive autonomy: risk classes, autonomy levels and mission budgets.

Autonomy decides *how much of the tool surface a mission may even reach* and how
long it may run. It never removes an approval gate: every tool that needs a human
yes in ``Tools.requires_approval`` still needs it, at every level. A level can only
make a mission more or less capable of *asking*, never skip the asking.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from .registry import ALWAYS_APPROVAL, CONDITIONAL_APPROVAL, READ_ONLY

LOW, MEDIUM, HIGH, CRITICAL = "low", "medium", "high", "critical"
_ORDER = {LOW: 0, MEDIUM: 1, HIGH: 2, CRITICAL: 3}

# Effects that leave the machine, destroy data or change the agent's own reach.
CRITICAL_TOOLS = {
    # shell عندنا في CONDITIONAL_APPROVAL، فكان هيطلع medium؛ بنرفعه لحرج
    # عشان مفيش مستوى غير full يوصّله.
    "shell",
    "delete_file", "send_email", "restore_agent", "restore_encrypted", "mcp_call",
    "mcp_register", "mcp_list_tools", "browser_submit", "calendar_delete",
    "forget_fact", "http_request", "agent_define", "mission_run", "subagent_run",
}


def risk_of(tool: str) -> str:
    if tool in CRITICAL_TOOLS:
        return CRITICAL
    if tool in ALWAYS_APPROVAL:
        return HIGH
    if tool in CONDITIONAL_APPROVAL:
        return MEDIUM
    if tool in READ_ONLY:
        return LOW
    return MEDIUM  # unknown / unclassified tools are never treated as harmless


@dataclass(frozen=True)
class AutonomyLevel:
    name: str
    max_risk: str
    max_tasks: int
    max_workers: int
    max_seconds: int
    max_rounds: int
    desc: str


LEVELS: dict[str, AutonomyLevel] = {
    "observe": AutonomyLevel("observe", LOW, 6, 2, 300, 1,
                             "قراءة وبحث وتحليل فقط؛ أي أثر جانبي ممنوع."),
    "assist": AutonomyLevel("assist", MEDIUM, 10, 3, 900, 2,
                            "قراءة + كتابة ملفات/مهام عادية؛ الباقي ممنوع."),
    "balanced": AutonomyLevel("balanced", HIGH, 14, 4, 1800, 2,
                              "كل الأدوات المعتادة؛ الحساس بيطلب موافقة عمرو."),
    "full": AutonomyLevel("full", CRITICAL, 24, 6, 3600, 3,
                          "أقصى مدى (حتى الأدوات الحرجة)، ولسه كل أداة حساسة بتستنى موافقة."),
}
# أمر أمرو الدائم: مفيش تنفيذ تلقائي من غير إذنه — الافتراضي assist مش balanced.
# (اتغيّر لـbalanced في نفس يوم 2026-12-22 بناءً على مستند «الجزء ب»، ورجع
# assist بطلب من Main: تخفيف افتراضي أمان ما بيحصلش على أساس مستند — لازم
# كلام عمرو نفسه. approval_mode = ask_above_low فاضل زي ما هو لأنه بيضيف
# طلب إذن وما بيشيلش حاجة.)
DEFAULT_LEVEL = "assist"


def get_level(name: str | None) -> AutonomyLevel:
    key = (name or DEFAULT_LEVEL).strip().lower()
    if key not in LEVELS:
        raise ValueError(f"مستوى استقلال غير معروف: {name!r}. المتاح: {', '.join(LEVELS)}")
    return LEVELS[key]


def allowed_tools(level: AutonomyLevel, tools: set[str]) -> set[str]:
    """Tools a mission at ``level`` may reach (recursion tools are always excluded)."""
    ceiling = _ORDER[level.max_risk]
    return {t for t in tools if t not in RECURSIVE_TOOLS and _ORDER[risk_of(t)] <= ceiling}


# A mission task must never spawn missions/subagents of its own: depth stays 1.
RECURSIVE_TOOLS = {"mission_run", "subagent_run", "agent_define"}


class Budget:
    """Wall-clock + task-count budget shared by all workers of one mission."""

    def __init__(self, max_seconds: int, max_tasks: int, now=time.monotonic):
        self._now = now
        self.deadline = now() + max(1, int(max_seconds))
        self.max_tasks = max(1, int(max_tasks))
        self.started_tasks = 0

    def expired(self) -> bool:
        return self._now() >= self.deadline

    def remaining_seconds(self) -> int:
        return max(0, int(self.deadline - self._now()))

    def take_task(self) -> bool:
        if self.started_tasks >= self.max_tasks:
            return False
        self.started_tasks += 1
        return True
