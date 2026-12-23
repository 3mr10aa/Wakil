"""Durable Action Journal with atomic idempotency and one-shot approvals.

Lifecycle (canonical states, review 1.0.1 §4.7 / Phase 1):
``planned -> awaiting_approval -> executing -> succeeded | failed |
uncertain | compensated``.  Every transition may carry an ``evidence``
string (what was actually observed, never an assumption of success).

Crash rule: an action still ``executing`` when a new process opens the
journal may or may not have produced its side effect, so it is marked
``uncertain`` at startup and is *never* auto-reexecuted; a human (or a
reconciliation check against the external system) must resolve it first.

Legacy spellings ``done``/``running`` from v1.0.0 rows are normalised to
``succeeded``/``executing`` on read/write, and ``claim()`` keeps returning
the legacy ``"running"`` code for an in-flight action so existing callers
keep working; the journal itself only stores canonical states.

Read-back and real rollback (v1.0.16, build order item 2): a mutating file
action is not *done* because the tool said so. ``claim()`` takes a pre-image
of the target, ``record(..., "succeeded")`` reads the artifact back from disk
and compares it with the intent built from the raw arguments, and a mismatch
makes the action a failure that is undone for real — or, when the undo itself
fails, ``uncertain`` with ``needs_human`` and a loud evidence line. Groups
(``begin_group``/``group``) model one multi-step action: a failure inside an
open atomic group compensates the steps that already landed.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import shutil
import sys
import tempfile
import uuid

from .redact import redact, redact_obj
from . import effect_verify as _fx
import sqlite3
import threading
import time
from pathlib import Path

APPROVAL_TTL_SECONDS = 60 * 60
# Tools that always need an explicit human approval before execution.
# registry.ALWAYS_APPROVAL mirrors this set for registered tools; a test
# keeps the two in sync so the displayed policy matches execution (§5.2).
SENSITIVE = {
    "payment", "send_message", "send_email", "delete_file", "shell_destructive",
    "browser_purchase", "browser_submit", "browser_click", "browser_type",
    "calendar_delete", "calendar_add", "schedule_job",
    "run_python", "restricted_python", "computer_open_app", "clipboard_set",
    "sandbox_run",
    "organize_files", "move_file", "restore_agent", "mcp_register", "mcp_call",
    "forget_fact", "resolve_contradiction", "cancel_job", "subagent_run",
    "restore_encrypted", "mcp_list_tools",
    # §5.2: backup / audit export / memory reindex read or rewrite the
    # whole local state, so they are approval-gated like a restore.
    "backup_agent", "backup_encrypted", "audit_export", "memory_reindex",
    "browser_click_index", "restore_fact",
    # v1.0.16: تطوير النفس بيكتب على مهارات/إعداد التطبيق نفسه، فهو زي أي
    # أداة حساسة: موافقة صريحة قبل التنفيذ (وselfdev بيتحقق منها كمان).
    "selfdev_apply", "selfdev_undo",
    # UAA 1.1: مهمة كاملة، تعريف وكيل، وطلب HTTP خارجي — التلاتة بيمسّوا
    # الحي أو بيخرجوا بيانات، فالبوابة هنا كمان مش في السجل بس.
    "mission_run", "agent_define", "http_request",
}

STATES = ("planned", "awaiting_approval", "executing", "succeeded",
          "failed", "uncertain", "compensated")
_LEGACY_STATES = {"done": "succeeded", "running": "executing"}
TERMINAL_STATES = {"succeeded", "failed", "uncertain", "compensated"}
#: الأدوات اللي أثرها بيتشاف على القرص، فممكن نقرر بعد انقطاع: اتنفذت ولا لأ.
VERIFIABLE_TOOLS = {"write_file", "doc_write", "move_file", "delete_file"}
# Legal forward transitions for transition(); record() is the lenient
# upsert used by older callers and only refuses to resurrect a terminal
# action back into an in-flight state.
TRANSITIONS = {
    "planned": {"awaiting_approval", "executing", "failed"},
    "awaiting_approval": {"executing", "failed", "planned"},
    "executing": {"succeeded", "failed", "uncertain", "compensated"},
    # succeeded -> uncertain: the read-back failed and the undo could not be
    # completed, so the effect is unknown rather than clean.
    "succeeded": {"compensated", "uncertain"},
    "failed": {"compensated", "awaiting_approval"},
    "uncertain": {"compensated", "succeeded", "failed"},
    "compensated": set(),
}


def _json_or(raw, default):
    """JSON مخزّن في عمود → قيمة، والقيمة الافتراضية لو الصف قديم أو تالف."""
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def canonical_state(status: str) -> str:
    state = _LEGACY_STATES.get(str(status), str(status))
    if state not in STATES:
        raise ValueError(f"حالة إجراء غير معروفة: {status!r} (المتاح: {', '.join(STATES)})")
    return state
DESTRUCTIVE_TOKENS = (
    "rm ", "del ", "format", "shutdown", "mkfs", "drop table", "remove-item",
    "rd /s", "rmdir /s", "erase ", "diskpart", "reg delete",
)


def idempotency_key(tool: str, args: dict) -> str:
    blob = json.dumps({"tool": tool, "args": args}, sort_keys=True,
                     ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def needs_approval(tool: str, args: dict) -> bool:
    if tool in SENSITIVE:
        return True
    if tool == "shell":
        cmd = str(args.get("command", "")).lower()
        if any(tok in cmd for tok in DESTRUCTIVE_TOKENS):
            return True
        executable = cmd.strip().split(maxsplit=1)[0].replace(".exe", "") if cmd.strip() else ""
        return executable in {"python", "python3", "py", "git", "powershell", "pwsh", "cmd"}
    return False


class ActionLog:
    """SQLite-backed Action Journal (see module docstring for lifecycle).

    `claim` uses BEGIN IMMEDIATE so two HTTP worker threads cannot execute
    the same side effect concurrently. Succeeded, executing, failed,
    uncertain and compensated operations are never silently re-run with an
    identical idempotency key.
    """

    def __init__(self, db_path: str | Path, workspace_roots=None,
                 preimage_limit_bytes: int = _fx.DEFAULT_PREIMAGE_LIMIT,
                 strict_effects: bool = True,
                 auto_atomic_groups: bool = True):
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=15000")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS actions(
          id INTEGER PRIMARY KEY, idem_key TEXT UNIQUE NOT NULL, tool TEXT NOT NULL,
          args TEXT NOT NULL, status TEXT NOT NULL, result TEXT,
          evidence TEXT NOT NULL DEFAULT '',
          created_at REAL NOT NULL, finished_at REAL, updated_at REAL);
        CREATE TABLE IF NOT EXISTS approvals(
          id INTEGER PRIMARY KEY, idem_key TEXT NOT NULL, tool TEXT NOT NULL,
          args TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
          created_at REAL NOT NULL, decided_at REAL);
        CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status, created_at);
        """)
        # v1.0.0 -> 1.0.1 migration: evidence/updated_at columns, then
        # normalise legacy state spellings in place.
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(actions)")}
        if "evidence" not in cols:
            self.db.execute(
                "ALTER TABLE actions ADD COLUMN evidence TEXT NOT NULL DEFAULT ''")
        if "updated_at" not in cols:
            self.db.execute("ALTER TABLE actions ADD COLUMN updated_at REAL")
        for legacy, canon in _LEGACY_STATES.items():
            if legacy == "running":
                continue  # handled by crash recovery below, not renamed
            self.db.execute("UPDATE actions SET status=? WHERE status=?",
                            (canon, legacy))
        self.db.commit()
        self._migrate_v5()
        self._migrate_v6()
        self.strict_effects = bool(strict_effects)
        self.auto_atomic_groups = bool(auto_atomic_groups)
        self.preimage_limit_bytes = int(preimage_limit_bytes)
        self._tls = threading.local()
        self.last_compensation: list[dict] = []
        self.last_alert = ""
        self._configure_roots(db_path, workspace_roots)
        try:
            self.pruned_preimages = self.prune_preimages()
        except Exception:
            self.pruned_preimages = 0
        # Crash-uncertain recovery: anything left executing/running by a
        # previous process is uncertain, never auto-reexecuted.
        self.recovered_uncertain = self.mark_executing_uncertain(
            evidence="startup: action was executing when the previous "
                     "process stopped; side effect unknown, not reexecuted")

    # -- journal lifecycle -------------------------------------------------
    def _configure_roots(self, db_path, workspace_roots) -> None:
        """جذور مساحة العمل اللي الهدف بيتحلّ عليها.

        الجذور لازم تيجي من الإعداد الحقيقي (``cfg.workspace_dirs``). من
        غيرها التحقق بيبقى "مش قابل" مع السبب، مش حكم على ملف في مكان
        تاني: جذور غلط كانت هتقلّب كتابة سليمة إلى فشل.
        """
        if workspace_roots is not None:
            self.workspace_roots = [Path(p) for p in workspace_roots]
            self.roots_trusted = True
        else:
            # من غير جذور صريحة مفيش تحقق: تخمين الجذور بيحكم على ملف في
            # مكان تاني، وده أسوأ من "مش قابل للتحقق".
            self.workspace_roots = []
            self.roots_trusted = False
        raw = str(db_path)
        if raw.strip() in ("", ":memory:"):
            self.preimage_dir = Path(tempfile.gettempdir()) / "wakili-preimages"
        else:
            self.preimage_dir = Path(raw).resolve().parent / "action-preimages"

    def set_workspace_roots(self, roots, trusted: bool = True) -> None:
        self.workspace_roots = [Path(p) for p in (roots or [])]
        self.roots_trusted = bool(trusted)

    def _migrate_v6(self) -> None:
        """v1.0.16: النية، الملاحظة، الحكم، الرجوع، والصورة السابقة.

        من غير الأعمدة دي السجل بيسجل "الأداة نجحت" بس، مش حالة الهدف بعدها.
        الصفوف القديمة بتفضل مقروءة (NULL = مش معروف).
        """
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(actions)")}
        for name, decl in (("intent", "TEXT"), ("observed", "TEXT"),
                           ("verify", "TEXT"), ("undo", "TEXT"),
                           ("preimage", "TEXT"),
                           ("needs_human", "INTEGER NOT NULL DEFAULT 0"),
                           ("group_id", "TEXT")):
            if name not in cols:
                self.db.execute(f"ALTER TABLE actions ADD COLUMN {name} {decl}")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS action_groups("
            " group_id TEXT PRIMARY KEY, label TEXT NOT NULL DEFAULT '',"
            " atomic INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'open',"
            " created_at REAL NOT NULL, closed_at REAL,"
            " evidence TEXT NOT NULL DEFAULT '')")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_actions_group ON actions(group_id, id)")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_actions_human ON actions(needs_human, id)")
        self.db.commit()

    def mark_executing_uncertain(self, evidence: str = "") -> list[dict]:
        """Move every in-flight action to ``uncertain``; return them."""
        now = time.time()
        with self._lock:
            rows = [dict(r) for r in self.db.execute(
                "SELECT * FROM actions WHERE status IN ('executing','running')")]
            if rows:
                self.db.execute(
                    "UPDATE actions SET status='uncertain', finished_at=?, "
                    "updated_at=?, evidence=CASE WHEN evidence='' THEN ? "
                    "ELSE evidence || ' | ' || ? END "
                    "WHERE status IN ('executing','running')",
                    (now, now, redact(evidence), redact(evidence)))
                self.db.commit()
            return [self._with_state(r, status="uncertain") for r in rows]

    @staticmethod
    def _with_state(row: dict, status: str | None = None) -> dict:
        out = dict(row)
        out["status"] = _LEGACY_STATES.get(status or out.get("status", ""),
                                           status or out.get("status", ""))
        out["state"] = out["status"]
        out.setdefault("evidence", "")
        return out

    def plan(self, key: str, tool: str, args: dict, evidence: str = "") -> str:
        """Record intent before approval/execution; returns current state.

        Planning an already-known key never resets a terminal action.
        """
        now = time.time()
        with self._lock:
            row = self.db.execute(
                "SELECT status FROM actions WHERE idem_key=?", (key,)).fetchone()
            if row:
                return _LEGACY_STATES.get(row["status"], row["status"])
            self.db.execute(
                "INSERT INTO actions(idem_key,tool,args,status,result,evidence,"
                "created_at,updated_at,group_id) VALUES (?,?,?,'planned','',?,?,?,?)",
                (key, tool, json.dumps(redact_obj(args), ensure_ascii=False),
                 redact(evidence), now, now, self.current_group() or None))
            self.db.commit()
            return "planned"

    def transition(self, key: str, status: str, evidence: str | None = None,
                   result: str | None = None, args: dict | None = None) -> dict | None:
        """Strict lifecycle transition; illegal moves raise ValueError.

        ``args`` (raw, un-redacted) lets a success be read back and compared;
        without it the row is marked unverified instead of quietly trusted.
        """
        target = canonical_state(status)
        now = time.time()
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM actions WHERE idem_key=?", (key,)).fetchone()
            if row is None:
                return None
            current = _LEGACY_STATES.get(row["status"], row["status"])
            if target != current and target not in TRANSITIONS.get(current, set()):
                raise ValueError(
                    f"انتقال إجراء غير مسموح: {current} -> {target}")
            self.db.execute(
                "UPDATE actions SET status=?, result=COALESCE(?,result), "
                "evidence=CASE WHEN ? IS NULL THEN evidence ELSE ? END, "
                "finished_at=?, updated_at=? WHERE idem_key=?",
                (target, redact(result) if result is not None else None,
                 redact(evidence) if evidence is not None else None,
                 redact(evidence) if evidence is not None else None,
                 now if target in TERMINAL_STATES else row["finished_at"],
                 now, key))
            self.db.commit()
        if target == "succeeded":
            if args is not None:
                self._after_success(key, None, args, evidence or "")
            else:
                row = self.get_action(key) or {}
                if str(row.get("tool") or "") in _fx.FILE_TOOLS:
                    self._mark_verify(
                        key, "unverifiable",
                        "نجاح مسجل من غير الوسائط الخام، فمفيش قراءة بعد التنفيذ")
        return self.get_action(key)

    def compensate(self, key: str, evidence: str) -> dict | None:
        """Mark an action compensated (its effect was rolled back)."""
        return self.transition(key, "compensated", evidence=evidence)

    def claim(self, key: str, tool: str, args: dict) -> tuple[str, dict | None]:
        """Atomically reserve an action for execution.

        Returns ``("claimed", existing|None)`` when the caller may execute,
        otherwise the blocking state: ``succeeded``/``failed``/``uncertain``/
        ``compensated``/``awaiting_approval``, or the legacy ``"running"``
        code when another thread is already executing it. Uncertain actions
        are never claimed again automatically.
        """
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self.db.execute("SELECT * FROM actions WHERE idem_key=?", (key,)).fetchone()
                if row:
                    current = self._with_state(dict(row))
                    state = current["status"]
                    if state == "executing":
                        self.db.commit()
                        return "running", current
                    if state in TERMINAL_STATES:
                        self.db.commit()
                        return state, current
                    # planned, or awaiting_approval with a live approval.
                    if state == "awaiting_approval":
                        approved = self.db.execute(
                            "SELECT 1 FROM approvals WHERE idem_key=? AND status='approved' "
                            "AND created_at>=? LIMIT 1", (key, time.time() - APPROVAL_TTL_SECONDS)
                        ).fetchone()
                        if not approved:
                            self.db.commit()
                            return "awaiting_approval", current
                    self.db.execute(
                        "UPDATE actions SET status='executing', result='', "
                        "finished_at=NULL, updated_at=?, "
                        "group_id=COALESCE(group_id, ?) WHERE idem_key=?",
                        (time.time(), self.current_group() or None, key))
                    self.db.commit()
                    self._capture_preimage(key, tool, args)
                    return "claimed", current
                now = time.time()
                self.db.execute(
                    "INSERT INTO actions(idem_key,tool,args,status,result,evidence,"
                    "created_at,updated_at,group_id) VALUES (?,?,?,'executing','','',?,?,?)",
                    (key, tool, json.dumps(redact_obj(args), ensure_ascii=False), now, now,
                     self.current_group() or None))
                self.db.commit()
                self._capture_preimage(key, tool, args)
                return "claimed", None
            except Exception:
                self.db.rollback()
                raise

    def already_done(self, key: str) -> dict | None:
        """The succeeded action for this key, if any (legacy name kept)."""
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM actions WHERE idem_key=? "
                "AND status IN ('succeeded','done')", (key,)).fetchone()
            return self._with_state(dict(row)) if row else None

    def _migrate_v5(self) -> None:
        """v1.0.13: الإجراء بينتمي لمهمة وخطوة، مش للوقت بس.

        من غير العمودين دول، خطوة خطة كانت بتاخد صف إجراء عمله actor تاني
        في نفس اللحظة كدليل. الصفوف القديمة بتفضل مقروءة (NULL = مش معروف).
        """
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(actions)")}
        if "run_id" not in cols:
            self.db.execute("ALTER TABLE actions ADD COLUMN run_id TEXT")
        if "step_idx" not in cols:
            self.db.execute("ALTER TABLE actions ADD COLUMN step_idx INTEGER")
        acols = {r[1] for r in self.db.execute("PRAGMA table_info(approvals)")}
        if "args_exact" not in acols:
            # نسختان: واحدة معروضة/مدققة (منقّحة) وواحدة للتنفيذ (بالقيم
            # الفعلية). خلطهم كان معناه إن اللي بيتنفذ مش اللي اتوافق عليه.
            self.db.execute("ALTER TABLE approvals ADD COLUMN args_exact TEXT")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_actions_run ON actions(run_id, step_idx)")
        self.db.commit()

    def record(self, key: str, tool: str, args: dict, status: str,
               result: str = "", evidence: str = "",
               run_id: str = "", step_idx: int | None = None) -> bool:
        """Lenient journal upsert (legacy ``done``/``running`` accepted).

        Refuses (returns False, writes nothing) to resurrect a terminal
        action into planned/awaiting/executing, except failed ->
        awaiting_approval when the user is asked again after a rejection.
        """
        state = canonical_state(status)
        result, evidence = redact(result), redact(evidence)
        now = time.time()
        with self._lock:
            row = self.db.execute(
                "SELECT status FROM actions WHERE idem_key=?", (key,)).fetchone()
            if row:
                current = _LEGACY_STATES.get(row["status"], row["status"])
                if (current in TERMINAL_STATES
                        and state in {"planned", "awaiting_approval", "executing"}
                        and not (current == "failed" and state == "awaiting_approval")):
                    return False
            self.db.execute(
                "INSERT INTO actions(idem_key,tool,args,status,result,evidence,"
                "created_at,finished_at,updated_at,run_id,step_idx,group_id)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(idem_key) DO UPDATE SET status=excluded.status,"
                "result=excluded.result,"
                "evidence=CASE WHEN excluded.evidence='' THEN actions.evidence "
                "ELSE excluded.evidence END,"
                "finished_at=excluded.finished_at,updated_at=excluded.updated_at,"
                "run_id=COALESCE(excluded.run_id, actions.run_id),"
                "step_idx=COALESCE(excluded.step_idx, actions.step_idx),"
                "group_id=COALESCE(excluded.group_id, actions.group_id)",
                (key, tool, json.dumps(redact_obj(args), ensure_ascii=False),
                 state, result, evidence, now,
                 now if state in TERMINAL_STATES else None, now,
                 run_id or None, step_idx, self.current_group() or run_id or None))
            self.db.commit()
        if state == "succeeded":
            # القراءة بعد التنفيذ: النجاح مش بيبقى نجاح غير لما الهدف يتقرا
            # ويطابق. المخالفة بترجع الإجراء وترمي استثناء للمنفّذ.
            self._after_success(key, tool, args, evidence)
        elif state in {"failed", "uncertain"}:
            self._after_failure(key, tool, args, state)
        return True

    def request_approval(self, key: str, tool: str, args: dict) -> int:
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self.db.execute(
                    "SELECT id FROM approvals WHERE idem_key=? AND status='pending' "
                    "AND created_at>=? ORDER BY id DESC LIMIT 1",
                    (key, time.time() - APPROVAL_TTL_SECONDS)).fetchone()
                if row:
                    self.db.commit()
                    return int(row["id"])
                cur = self.db.execute(
                    "INSERT INTO approvals(idem_key,tool,args,args_exact,created_at)"
                    " VALUES (?,?,?,?,?)",
                    (key, tool, json.dumps(redact_obj(args), ensure_ascii=False),
                     json.dumps(args, ensure_ascii=False), time.time()))
                self.db.commit()
                return int(cur.lastrowid)
            except Exception:
                self.db.rollback()
                raise

    def decide(self, approval_id: int, approved: bool) -> dict | None:
        """One request can decide a pending approval once; stale requests expire."""
        now = time.time()
        target = "approved" if approved else "rejected"
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute(
                    "UPDATE approvals SET status='expired', decided_at=? "
                    "WHERE id=? AND status='pending' AND created_at<?",
                    (now, approval_id, now - APPROVAL_TTL_SECONDS))
                cur = self.db.execute(
                    "UPDATE approvals SET status=?,decided_at=? WHERE id=? AND status='pending' "
                    "AND created_at>=?",
                    (target, now, approval_id, now - APPROVAL_TTL_SECONDS))
                row = self.db.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
                self.db.commit()
                if cur.rowcount != 1 or row is None:
                    return None
                return dict(row)
            except Exception:
                self.db.rollback()
                raise

    def approval_for(self, key: str) -> dict | None:
        """آخر موافقة معتمدة على المفتاح ده — للتسجيل، مش قرار.

        بتستخدمها `selfdev` عشان السجل يقول بأي موافقة اتنفذ التغيير.
        """
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM approvals WHERE idem_key=? AND status='approved' "
                "AND created_at>=? ORDER BY id DESC LIMIT 1",
                (key, time.time() - APPROVAL_TTL_SECONDS)).fetchone()
            return dict(row) if row else None

    def is_approved(self, key: str) -> bool:
        with self._lock:
            row = self.db.execute(
                "SELECT 1 FROM approvals WHERE idem_key=? AND status='approved' "
                "AND created_at>=? LIMIT 1", (key, time.time() - APPROVAL_TTL_SECONDS)
            ).fetchone()
            return row is not None

    def pending_approvals(self) -> list[dict]:
        now = time.time()
        with self._lock:
            self.db.execute(
                "UPDATE approvals SET status='expired',decided_at=? "
                "WHERE status='pending' AND created_at<?",
                (now, now - APPROVAL_TTL_SECONDS))
            self.db.commit()
            rows = self.db.execute(
                "SELECT * FROM approvals WHERE status='pending' ORDER BY id").fetchall()
            return [dict(r) for r in rows]

    def get_approval(self, approval_id: int) -> dict | None:
        now = time.time()
        with self._lock:
            self.db.execute(
                "UPDATE approvals SET status='expired',decided_at=? "
                "WHERE id=? AND status='pending' AND created_at<?",
                (now, approval_id, now - APPROVAL_TTL_SECONDS))
            self.db.commit()
            row = self.db.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
            return dict(row) if row else None

    def get_action(self, key: str) -> dict | None:
        with self._lock:
            row = self.db.execute("SELECT * FROM actions WHERE idem_key=?", (key,)).fetchone()
            return self._with_state(dict(row)) if row else None

    def trace(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return [self._with_state(dict(r)) for r in self.db.execute(
                "SELECT * FROM actions ORDER BY id DESC LIMIT ?", (limit,))]

    def record_event(self, tool: str, args: dict, status: str,
                     result: str = "", evidence: str = "",
                     run_id: str = "", step_idx: int | None = None) -> str:
        """Unique journal row for read-only executions (never replayed)."""
        key = f"ro:{tool}:{uuid.uuid4().hex[:16]}"
        self.record(key, tool, args, status, result, evidence=evidence,
                    run_id=run_id, step_idx=step_idx)
        return key

    def pending_grouped(self) -> dict:
        """Approval batching: pending approvals grouped by tool."""
        groups: dict[str, list[dict]] = {}
        for item in self.pending_approvals():
            groups.setdefault(item["tool"], []).append(item)
        return groups

    # -- إثبات الأثر والرجوع (v1.0.16) ------------------------------------
    def _alert(self, message: str) -> None:
        """إعلان بصوت عالي: رسالة على stderr + آخر إعلان محفوظ على الكائن.

        السجل هو المكان الدائم اللي بيتقرا بعد كده؛ الرسالة دي عشان اللي
        شايف التشغيل ما يفوّتش حالة اترجع نصها.
        """
        text = redact(str(message))
        self.last_alert = text
        try:
            sys.stderr.write("[effect] " + text + "\n")
            sys.stderr.flush()
        except Exception:
            pass

    def current_group(self) -> str:
        return str(getattr(self._tls, "group", "") or "")

    def _append_evidence(self, key: str, note: str) -> None:
        if not note:
            return
        note = redact(note)
        with self._lock:
            self.db.execute(
                "UPDATE actions SET evidence=CASE WHEN evidence='' THEN ? "
                "ELSE evidence || ' | ' || ? END, updated_at=? WHERE idem_key=?",
                (note, note, time.time(), key))
            self.db.commit()

    def _mark_verify(self, key: str, verdict: str, detail: str = "") -> None:
        with self._lock:
            self.db.execute(
                "UPDATE actions SET verify=?, observed=?, updated_at=? WHERE idem_key=?",
                (verdict,
                 json.dumps({"note": redact(detail)}, ensure_ascii=False),
                 time.time(), key))
            self.db.commit()

    # -- الصورة السابقة: المادة الوحيدة اللي الرجوع بيشتغل عليها ---------
    def _snapshot_path(self, raw: str, key: str, tag: str) -> _fx.PreImage:
        resolved = _fx.resolve_target(raw, self.workspace_roots) if raw else ""
        if not resolved:
            return _fx.PreImage(existed=False, restorable=False,
                                reason=f"مسار {tag} مش معروف ({raw or 'فاضي'})")
        path = Path(resolved)
        try:
            if path.is_dir():
                return _fx.PreImage(existed=True, restorable=False,
                                    reason=f"{tag} مجلد — النسخة السابقة للملفات بس")
            if not path.is_file():
                return _fx.PreImage(existed=False, restorable=True)
            size = path.stat().st_size
            digest = _fx.sha256_file(path)
            if size > self.preimage_limit_bytes:
                return _fx.PreImage(
                    existed=True, sha256=digest, size=size, restorable=False,
                    reason=(f"{tag} أكبر من سقف الصورة السابقة "
                            f"({size} > {self.preimage_limit_bytes} بايت)"))
            self.preimage_dir.mkdir(parents=True, exist_ok=True)
            payload = self.preimage_dir / f"{key}.{tag}.bin"
            shutil.copyfile(path, payload)
            if _fx.sha256_file(payload) != digest:
                payload.unlink(missing_ok=True)
                return _fx.PreImage(existed=True, sha256=digest, size=size,
                                    restorable=False,
                                    reason="نسخة الصورة السابقة اتقرت مختلفة عن الأصل")
            return _fx.PreImage(existed=True, sha256=digest, size=size,
                                payload=str(payload), restorable=True)
        except OSError as exc:
            return _fx.PreImage(existed=path.exists(), restorable=False,
                                reason=f"تعذرت قراءة {tag}: {type(exc).__name__}: {exc}")

    def _capture_preimage(self, key: str, tool: str, args: dict) -> _fx.PreImage | None:
        """بتتاخد وقت الحجز، قبل ما الأداة تلمس أي حاجة."""
        if tool not in _fx.FILE_TOOLS:
            return None
        args = dict(args or {})
        try:
            return self._capture_preimage_unsafe(key, tool, args)
        except Exception as exc:  # الصورة مش ممكن تمنع التنفيذ نفسه
            return _fx.PreImage(restorable=False,
                                reason=f"{type(exc).__name__}: {exc}")

    def _capture_preimage_unsafe(self, key: str, tool: str, args: dict) -> _fx.PreImage:
        try:
            if tool in _fx.MOVE_TOOLS:
                pre = self._snapshot_path(str(args.get("source") or ""), key, "source")
            else:
                pre = self._snapshot_path(
                    str(args.get("path") or args.get("output") or ""), key, "target")
        except Exception as exc:  # الصورة مش ممكن تمنع التنفيذ
            pre = _fx.PreImage(restorable=False,
                               reason=f"{type(exc).__name__}: {exc}")
        with self._lock:
            self.db.execute("UPDATE actions SET preimage=?, updated_at=? WHERE idem_key=?",
                            (pre.to_json(), time.time(), key))
            self.db.commit()
        return pre

    def _preimage_from_row(self, row: dict) -> _fx.PreImage:
        raw = row.get("preimage") or ""
        if not raw:
            return _fx.PreImage(restorable=False,
                                reason="مفيش صورة سابقة اتاخدت قبل التنفيذ")
        try:
            data = json.loads(raw)
            return _fx.PreImage(existed=bool(data.get("existed")),
                                sha256=str(data.get("sha256") or ""),
                                size=int(data.get("size") or 0),
                                payload=str(data.get("payload") or ""),
                                restorable=bool(data.get("restorable", True)),
                                reason=str(data.get("reason") or ""))
        except (ValueError, TypeError):
            return _fx.PreImage(restorable=False, reason="صورة سابقة مش مقروءة")

    def _intent_from_row(self, row: dict) -> _fx.Intent | None:
        raw = row.get("intent") or ""
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        intent = _fx.Intent(tool=str(data.get("tool") or ""),
                            verb=str(data.get("verb") or ""),
                            predicate=str(data.get("predicate") or ""),
                            target=str(data.get("target") or ""),
                            resolved=str(data.get("resolved") or ""),
                            source=str(data.get("source") or ""),
                            source_resolved=str(data.get("source_resolved") or ""),
                            expected_norm=str(data.get("expected_norm") or ""),
                            reason=str(data.get("reason") or ""),
                            trusted_roots=bool(data.get("trusted_roots", True)))
        for field, value in (("expected", data.get("expected") or {}),
                             ("source_expected", data.get("source_expected") or {})):
            try:
                art = _fx.Artifact(kind=str(value.get("kind") or "missing"),
                                   sha256=str(value.get("sha256") or ""),
                                   size=int(value.get("size") or 0))
            except (AttributeError, TypeError, ValueError):
                art = _fx.Artifact()
            setattr(intent, field, art)
        return intent

    # -- القراءة بعد التنفيذ ----------------------------------------------
    def attribute(self, key: str, run_id: str, step_idx: int | None) -> None:
        """يربط الصف بالمهمة/الخطوة من أول لحظة، قبل التنفيذ."""
        if not run_id:
            return
        with self._lock:
            self.db.execute(
                "UPDATE actions SET run_id=?, step_idx=? WHERE idem_key=? "
                "AND (run_id IS NULL OR run_id='')",
                (str(run_id), step_idx, key))
            self.db.commit()

    def reconcile_after_crash(self, key: str, tool: str, args: dict) -> tuple[str, str]:
        """صف «executing» سابه انقطاع: نقرر من الأثر اللي على القرص.

        **القاعدة الذهبية** (من شغل ٢٣ ديسمبر، والسبب إنها مكتوبة هنا):
        * أثر **قابل للتحقق** + **موجود** => ``succeeded``: الخطوة تقفل بدليلها
          وحكم المراجع، وما بتتعادش.
        * أثر **قابل للتحقق** + **مش موجود** => المحاولة بتتشال والخطوة تتعاد:
          ده **تأخير مش فشل**.
        * أثر **مش قابل للتحقق** (بريد، دفع، نداء خارجي) => ``uncertain``
          و**ما بتتعادش أبدًا**: إعادة كتابة ملف غلطة صغيرة، وإعادة إرسال بريد
          أو دفعة مالية كارثة مالهاش رجعة.

        ``VERIFIABLE_TOOLS`` **قائمة سماح مقفولة**: أداة جديدة تتحط فيها بالاسم
        عن قصد. أي أداة مش معروفة = «مش قابلة للتحقق» افتراضيًا.

        مسح الصف مش إخفاء: بيترجع سببه للمستدعي وبيتسجل في إطار المهمة.
        بيرجع ``("succeeded"|"dropped"|"unknown", سبب)``.
        """
        from . import effect_verify as _fx
        # الأدوات اللي أثرها بيتشاف على القرص. أي أداة تانية (بريد، دفع،
        # نداء خارجي) **ما تتشالش أبدًا**: مش عارفين حصلت ولا لأ، فبتفضل
        # uncertain ومش بتتنفذ تاني لوحدها.
        if str(tool) not in VERIFIABLE_TOOLS:
            reason = f"أداة {tool} مفيش طريقة نتحقق من أثرها"
            with self._lock:
                self.db.execute(
                    "UPDATE actions SET status='uncertain', evidence=?, "
                    "finished_at=?, updated_at=? WHERE idem_key=? AND status='executing'",
                    (reason, time.time(), time.time(), key))
                self.db.commit()
            return "unknown", reason
        # فحص وجود سريع الأول: لو الهدف ما اتخلقش أصلاً، المحاولة ماتركتش أثر
        # — وده مش «مش قادر أتحقق»، ده «مفيش أثر» بشكل قاطع.
        try:
            a = args or {}
            if tool in {"write_file", "doc_write"}:
                target = _fx.resolve_target(str(a.get("path") or ""), self.workspace_roots)
                if not Path(target).exists():
                    self._drop_attempt(key)
                    return "dropped", "الملف الهدف ما اتخلقش: مفيش أثر"
            elif tool == "move_file":
                dest = _fx.resolve_target(str(a.get("destination") or ""),
                                          self.workspace_roots)
                if not Path(dest).exists():
                    self._drop_attempt(key)
                    return "dropped", "الوجهة ما اتخلقتش: مفيش أثر"
        except Exception:                             # noqa: BLE001
            pass
        try:
            intent = _fx.intent_for(tool, args or {}, self.workspace_roots)
            observed = _fx.observe(intent)
            verdict = _fx.compare(intent, observed)
            matched = bool(getattr(verdict, "matched", False))
            detail = str(getattr(verdict, "detail", "") or getattr(verdict, "reason", ""))
        except Exception as exc:                      # noqa: BLE001
            return "unknown", f"مش قادر أتحقق من الأثر: {type(exc).__name__}"
        if matched:
            with self._lock:
                self.db.execute(
                    "UPDATE actions SET status='succeeded', result=?, evidence=?, "
                    "verify='matched', finished_at=?, updated_at=? WHERE idem_key=?",
                    (f"اتنفذ قبل الانقطاع: {detail}", f"reconcile: {detail}",
                     time.time(), time.time(), key))
                self.db.commit()
            return "succeeded", detail
        self._drop_attempt(key)
        return "dropped", (detail or "الأثر مش موجود على القرص")

    def _drop_attempt(self, key: str) -> None:
        """يشيل محاولة ماتركتش أثر، عشان نفس النداء يقدر يتنفذ تاني."""
        with self._lock:
            self.db.execute(
                "DELETE FROM actions WHERE idem_key=? AND status IN "
                "('executing','uncertain','planned')", (key,))
            self.db.commit()

    def verify_action(self, key: str, tool: str, args: dict) -> dict:
        """يقرا الهدف الحقيقي ويقارنه بالنية؛ بيسجل النتيجة في السجل.

        لازم الوسائط الخام: الوسائط المخزنة منقّحة، وحساب هاش من محتوى منقّح
        كان هيطلع "مخالف" على كتابة سليمة.
        """
        row = self.get_action(key)
        if row is None:
            return {"key": key, "verdict": "unknown", "detail": "الإجراء مش في السجل"}
        tool = tool or str(row.get("tool") or "")
        pre = self._preimage_from_row(row)
        intent = _fx.intent_for(tool, args or {}, self.workspace_roots, pre=pre,
                                trusted_roots=self.roots_trusted)
        if tool not in _fx.FILE_TOOLS:
            verdict = _fx.Verdict("unverifiable", intent.reason)
            obs = _fx.Observation()
        else:
            obs = _fx.observe(intent)
            verdict = _fx.compare(intent, obs)
        now = time.time()
        with self._lock:
            self.db.execute(
                "UPDATE actions SET intent=?, observed=?, verify=?, updated_at=? "
                "WHERE idem_key=?",
                (intent.to_json(),
                 json.dumps({**obs.as_dict(), "verdict_detail": verdict.detail,
                             "differences": list(verdict.differences)},
                            ensure_ascii=False),
                 verdict.verdict, now, key))
            self.db.commit()
        return {"key": key, "tool": tool, "verdict": verdict.verdict,
                "detail": verdict.detail, "differences": list(verdict.differences),
                "intent": intent.as_dict(), "observed": obs.as_dict()}

    def verification_report(self, key: str) -> dict | None:
        """كل اللي السجل عارفه عن إجراء واحد: المطلوب، الملاحظ، الحكم، اللي اترجع."""
        row = self.get_action(key)
        if row is None:
            return None
        intent = self._intent_from_row(row)
        pre = self._preimage_from_row(row)
        return {"key": key, "tool": row.get("tool", ""), "status": row.get("status", ""),
                "intended": intent.as_dict() if intent else None,
                "intended_brief": intent.brief() if intent else "مفيش نية مسجلة",
                "observed": _json_or(row.get("observed"), {}),
                "verdict": row.get("verify") or "",
                "undone": _json_or(row.get("undo"), []),
                "preimage": pre.as_dict(), "needs_human": bool(row.get("needs_human")),
                "evidence": row.get("evidence", ""),
                "result": row.get("result", "")}

    def _after_success(self, key: str, tool: str | None, args: dict, evidence: str) -> None:
        """نجاح الأداة مش دليل. الهدف يتقرا ويطابق، وإلا الإجراء فاشل ويترجع.

        أي خطأ غير متوقع في التحقق نفسه بيتسجل "مش قابل للتحقق" — مابيتحوّلش
        لفشل إجراء سليم، ومابيتخبّاش.
        """
        try:
            self._after_success_unsafe(key, tool, args, evidence)
        except _fx.EffectMismatch:
            raise
        except Exception as exc:
            self._mark_verify(key, "unverifiable",
                              f"خطأ أثناء التحقق: {type(exc).__name__}: {exc}")

    def _after_success_unsafe(self, key: str, tool: str | None, args: dict,
                              evidence: str) -> None:
        if not getattr(self, "strict_effects", True):
            self._mark_verify(key, "unverifiable", "التحقق مقفول بالإعداد")
            return
        row = self.get_action(key)
        if row is None:
            return
        tool = tool or str(row.get("tool") or "")
        if tool not in _fx.FILE_TOOLS:
            if tool in SENSITIVE:
                # أداة بتغيّر حالة خارجية (إيميل، تقويم، شراء، شِل) ومالهاش
                # محوّل أثر لسه. بنسجلها "مش متحققة" بصراحة، مش "نجحت".
                self._mark_verify(
                    key, "unverifiable",
                    "أثر الأداة مش ملف على القرص — محتاج محوّل أثر للأداة دي")
            return
        report = self.verify_action(key, tool, args)
        verdict = report.get("verdict")
        if verdict == "matched":
            self._append_evidence(key, "read-back: " + report.get("detail", ""))
            return
        if verdict == "unverifiable":
            # مش بنلمس الدليل اللي المنفّذ كتبه: السبب بيتسجل في عمود الحكم
            # والملاحظة، عشان أي قارئ للسجل يشوف ليه الإجراء مش متحقق.
            self._mark_verify(key, "unverifiable", report.get("detail", ""))
            return
        # رجوع لحظي: الاختلاف نفسه هو أثر التنفيذ اللي لسه خلصان، فمفيش
        # حماية "تغيير خارجي" هنا — دي مكانها في الرجوع اللي بيحصل بعد وقت.
        undo = self._undo_action(key, reason="القراءة بعد التنفيذ مش مطابقة",
                                 strict=False)
        undo_ok = bool(undo.get("ok"))
        state = "compensated" if undo_ok else "uncertain"
        now = time.time()
        with self._lock:
            self.db.execute(
                "UPDATE actions SET status=?, needs_human=?, finished_at=?, updated_at=? "
                "WHERE idem_key=?",
                (state, 0 if undo_ok else 1, now, now, key))
            self.db.commit()
        head = ("↩︎ " if undo_ok else "⛔ ")
        note = (f"{head}read-back مخالف: {report.get('detail', '')} | "
                f"الرجوع: {undo.get('summary', '')}")
        self._append_evidence(key, note)
        if not undo_ok:
            self._alert(f"{tool} ({key}): الأثر مش مطابق والرجوع فشل — محتاج تدخل بشري. "
                        f"{report.get('detail', '')} | {undo.get('summary', '')}")
        raise _fx.EffectMismatch(
            f"{tool}: اللي اتكتب مش مطابق للمطلوب — {report.get('detail', '')}"
            + ("؛ تم الرجوع عن الأثر" if undo_ok
               else "؛ الرجوع فشل والحالة محتاجة تدخل بشري"),
            evidence=self._evidence_of(key), compensated=undo_ok,
            uncertain=not undo_ok)

    def _evidence_of(self, key: str) -> str:
        row = self.get_action(key) or {}
        return str(row.get("evidence") or "")

    def _undo_action(self, key: str, reason: str = "", strict: bool = True) -> dict:
        """بينفّذ الرجوع المسجل للإجراء ده ويرجّع نتيجة صريحة."""
        row = self.get_action(key)
        if row is None:
            return {"ok": False, "steps": [], "summary": "الإجراء مش في السجل"}
        intent = self._intent_from_row(row)
        pre = self._preimage_from_row(row)
        if intent is None:
            return {"ok": False, "steps": [],
                    "summary": "مفيش نية مسجلة، فمفيش رجوع أعمله (محتاج مراجعة بشرية)"}
        steps = _fx.plan_undo(intent, pre)
        if not steps:
            return {"ok": False, "steps": [],
                    "summary": pre.reason or "الأداة دي مالهاش رجوع معروف"}
        results = _fx.run_undo(steps, strict=strict)
        ok = bool(results) and all(bool(r.get("ok")) for r in results)
        with self._lock:
            self.db.execute("UPDATE actions SET undo=?, updated_at=? WHERE idem_key=?",
                            (json.dumps(results, ensure_ascii=False), time.time(), key))
            self.db.commit()
        return {"ok": ok, "steps": results, "summary": _fx.undo_summary(results),
                "reason": reason}

    def _after_failure(self, key: str, tool: str, args: dict, state: str) -> None:
        """خطوة فشلت جوّه مجموعة ذرّية: اللي قبلها بيترجع، مش يفضل نصه متطبق.

        الاستثناء الأصلي للأداة ممنوع يتغطّى: أي خطأ هنا بيتسجل ومابيتنشرش.
        """
        try:
            self._after_failure_unsafe(key, tool, args, state)
        except Exception as exc:
            self._alert(f"رجوع المجموعة وقع: {type(exc).__name__}: {exc}")

    def _after_failure_unsafe(self, key: str, tool: str, args: dict, state: str) -> None:
        if not getattr(self, "auto_atomic_groups", True):
            return
        row = self.get_action(key) or {}
        group_id = str(row.get("group_id") or "")
        if not group_id:
            return
        info = self.group_state(group_id)
        if not info or info.get("status") != "open" or not info.get("atomic"):
            return
        prior = self.db.execute(
            "SELECT COUNT(*) FROM actions WHERE group_id=? AND status IN "
            "('succeeded','uncertain')", (group_id,)).fetchone()[0]
        if not prior:
            return
        self.rollback_group(
            group_id,
            reason=f"الخطوة {tool} فشلت ({state}) — رجوع الخطوات اللي قبلها")

    # -- المجموعات: فعل متعدد الخطوات -------------------------------------
    def begin_group(self, group_id: str | None = None, label: str = "",
                    atomic: bool = True) -> str:
        gid = str(group_id or f"grp:{uuid.uuid4().hex[:12]}")
        now = time.time()
        with self._lock:
            self.db.execute(
                "INSERT INTO action_groups(group_id,label,atomic,status,created_at,evidence)"
                " VALUES (?,?,?,'open',?,'') ON CONFLICT(group_id) DO NOTHING",
                (gid, redact(label)[:200], 1 if atomic else 0, now))
            self.db.commit()
        self._tls.group = gid
        return gid

    def end_group(self, group_id: str | None = None, status: str = "closed") -> None:
        gid = str(group_id or self.current_group())
        if not gid:
            return
        with self._lock:
            self.db.execute(
                "UPDATE action_groups SET status=?, closed_at=? "
                "WHERE group_id=? AND status='open'",
                (status, time.time(), gid))
            self.db.commit()
        if self.current_group() == gid:
            self._tls.group = ""

    @contextlib.contextmanager
    def group(self, label: str = "", atomic: bool = True, group_id: str | None = None):
        """فعل واحد متعدد الخطوات: استثناء جوّاه بيرجّع اللي اتطبّق."""
        gid = self.begin_group(group_id, label=label, atomic=atomic)
        try:
            yield gid
        except Exception as exc:
            try:
                self.rollback_group(gid, reason=f"استثناء أثناء المجموعة: "
                                                f"{type(exc).__name__}: {exc}")
            except Exception as rollback_exc:
                self._alert(f"رجوع المجموعة {gid} وقع: "
                            f"{type(rollback_exc).__name__}: {rollback_exc}")
            raise
        else:
            self.end_group(gid)
        finally:
            if self.current_group() == gid:
                self._tls.group = ""

    def group_state(self, group_id: str) -> dict | None:
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM action_groups WHERE group_id=?", (str(group_id),)).fetchone()
            return dict(row) if row else None

    def rollback_group(self, group_id: str, reason: str = "",
                       force: bool = False) -> dict:
        """أمر واحد بيرجّع كل خطوة نجحت في المجموعة، بترتيب عكسي."""
        gid = str(group_id)
        info = self.group_state(gid)
        if info is None:
            # مجموعة مش معلنة (مثلًا تشغيل خطة): أمر الرجوع بيفتحها لنفسه،
            # بغير ذرّية تلقائية — الرجوع هنا بأمر صريح، مش بقرار من نفسه.
            previous = self.current_group()
            self.begin_group(gid, label="رجوع بأمر", atomic=False)
            self._tls.group = previous
            info = self.group_state(gid)
        if info is None:
            return {"group_id": gid, "ok": False, "undone": [], "failed": [],
                    "summary": "المجموعة مش معروفة في السجل"}
        if info.get("status") != "open" and not force:
            return {"group_id": gid, "ok": info.get("status") == "rolled_back",
                    "undone": [], "failed": [],
                    "summary": f"المجموعة حالتها {info.get('status')} — مفيش رجوع تاني"}
        rows = [dict(r) for r in self.db.execute(
            "SELECT * FROM actions WHERE (group_id=? OR run_id=?) AND status IN "
            "('succeeded','uncertain') ORDER BY COALESCE(step_idx,0) DESC, id DESC",
            (gid, gid))]
        undone, failed = [], []
        for row in rows:
            key = row["idem_key"]
            if row["status"] == "uncertain":
                with self._lock:
                    self.db.execute(
                        "UPDATE actions SET needs_human=1, updated_at=? WHERE idem_key=?",
                        (time.time(), key))
                    self.db.commit()
                self._append_evidence(
                    key, "⛔ الرجوع مستحيل: أثر الخطوة غير مؤكد، محتاج تدخل بشري")
                failed.append({"key": key, "tool": row["tool"],
                               "reason": "أثر غير مؤكد"})
                continue
            res = self._undo_action(key, reason=reason or "رجوع مجموعة")
            now = time.time()
            if res.get("ok"):
                with self._lock:
                    self.db.execute(
                        "UPDATE actions SET status='compensated', needs_human=0, "
                        "finished_at=?, updated_at=? WHERE idem_key=?",
                        (now, now, key))
                    self.db.commit()
                self._append_evidence(key, f"↩︎ رجوع المجموعة: {res.get('summary', '')}"
                                           + (f" ({reason})" if reason else ""))
                undone.append({"key": key, "tool": row["tool"],
                               "summary": res.get("summary", "")})
            else:
                with self._lock:
                    self.db.execute(
                        "UPDATE actions SET status='uncertain', needs_human=1, "
                        "finished_at=?, updated_at=? WHERE idem_key=?",
                        (now, now, key))
                    self.db.commit()
                self._append_evidence(
                    key, f"⛔ رجوع المجموعة فشل: {res.get('summary', '')} — "
                         "الحالة محتاجة تدخل بشري")
                failed.append({"key": key, "tool": row["tool"],
                               "reason": res.get("summary", "")})
        status = "rollback_failed" if failed else "rolled_back"
        summary = (f"اترجع {len(undone)} خطوة" + (f" وفشل {len(failed)}" if failed else "")
                   + (f" — {reason}" if reason else ""))
        with self._lock:
            self.db.execute(
                "UPDATE action_groups SET status=?, closed_at=?, evidence=? "
                "WHERE group_id=?",
                (status, time.time(), redact(summary), gid))
            self.db.commit()
        self.last_compensation = {"group_id": gid, "status": status,
                                  "undone": undone, "failed": failed,
                                  "summary": summary}
        if failed:
            self._alert(f"مجموعة {gid}: الرجوع فشل في {len(failed)} خطوة — "
                        f"محتاجة تدخل بشري. {summary}")
        return {"group_id": gid, "ok": not failed, "undone": undone,
                "failed": failed, "summary": summary, "status": status}

    def rollback_run(self, run_id: str, reason: str = "") -> dict:
        """اسم بديل مقروء: رجوع كل اللي نجح في تشغيل خطة معيّن."""
        return self.rollback_group(run_id, reason=reason)

    def human_queue(self) -> list[dict]:
        """الإجراءات اللي محتاجة عين إنسان — مايتقالش عليها اترجعت."""
        with self._lock:
            return [self._with_state(dict(r)) for r in self.db.execute(
                "SELECT * FROM actions WHERE needs_human=1 ORDER BY id DESC")]

    def prune_preimages(self, days: float = 30,
                        keep_succeeded_days: float = 30) -> int:
        """تنضيف الصور السابقة القديمة: المادة الخام للرجوع بتاخد مساحة.

        الصور بتفضل مدة كافية للرجوع المتأخر، وبعدها بتتمسح — ومجموعة لسه
        مفتوحة بتستثنى دايمًا. اللي صورته اتمسحت بيتقال عليه "مفيش صورة
        سابقة" لو حد طلب رجوعه، مش يتدّعى إنه رجع.
        """
        cutoff = time.time() - float(days) * 86400
        cutoff_ok = time.time() - float(keep_succeeded_days) * 86400
        removed = 0
        with self._lock:
            rows = self.db.execute(
                "SELECT idem_key FROM actions WHERE ("
                " (status IN ('compensated','failed') "
                "  AND COALESCE(updated_at, created_at) < ?)"
                " OR (status='succeeded' AND COALESCE(updated_at, created_at) < ?))"
                " AND (group_id IS NULL OR group_id NOT IN "
                "      (SELECT group_id FROM action_groups WHERE status='open'))",
                (cutoff, cutoff_ok)).fetchall()
            keys = [r[0] for r in rows]
        for key in keys:
            for path in self.preimage_dir.glob(f"{key}.*.bin"):
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed

    def close(self) -> None:
        with self._lock:
            self.db.close()
