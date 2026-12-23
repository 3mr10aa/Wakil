"""Tool policy modes + allow/deny rules (v1.0.3, merged from report).

Modes:
- default: existing approval gate decides.
- plan: read-only tools run; mutating tools are blocked with an
  explanation (the model must present a plan instead of executing).
- accept_edits: file-edit tools (write_file/doc_write) are auto-approved
  even on overwrite; sensitive actions (delete/send/pay/code/browser
  submit/...) still require explicit approval. Deny rules always win;
  allow rules auto-approve only non-sensitive tools.
Rules are fnmatch patterns over tool names, from config.toml.
"""
from __future__ import annotations
import fnmatch

EDIT_TOOLS = {"write_file", "doc_write"}

def _match(rules, tool):
    return any(fnmatch.fnmatchcase(tool, str(r)) for r in (rules or []))

def decide(cfg, tool, *, read_only, sensitive, needs_approval, args=None):
    """Return (action, reason): action in allow|approve|block.
    allow = execute without approval; approve = approval gate;
    block = do not execute at all.

    approval_mode (قرار عمرو 2026-12-22): "ask_above_low" = الفعل LOW يتنفذ
    تلقائي، وأي فعل ASK يستنى إذن. "strict" = كل حاجة تستنى إذن.
    الترتيب: deny ← plan ← accept_edits ← allow ← approval_mode.
    """
    if _match(getattr(cfg, "policy_deny", []), tool):
        return "block", f"الأداة {tool} ممنوعة بقاعدة policy_deny في الإعدادات."
    mode = str(getattr(cfg, "policy_mode", "default") or "default").lower()
    if mode == "plan" and not read_only:
        return "block", (f"وضع الخطة (plan) شغال: {tool} أداة مغيّرة ولن تُنفذ. "
                         "اعرض خطة واضحة لعمرو وانتظر تحويل الوضع للتنفيذ.")
    if mode == "accept_edits" and tool in EDIT_TOOLS and not sensitive:
        return "allow", "accept_edits: تعديل ملفات معتمد تلقائياً."
    if _match(getattr(cfg, "policy_allow", []), tool) and not sensitive:
        return "allow", "policy_allow: أداة غير حساسة معتمدة بقاعدة."
    from .approvals import needs_human, mode_of
    _mode = mode_of(cfg)
    if needs_human(tool, args, read_only=read_only, sensitive=sensitive,
                   needs_approval=needs_approval, mode=_mode):
        return "approve", ("بوابة الموافقة (approval_mode=" + _mode + "): الفعل ده مش قراءة.")
    return "allow", "فعل قراءة منخفض المخاطر — تلقائي بلا موافقة."
