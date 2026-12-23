"""Durable dependency-aware task orchestration for UAA.

The orchestrator is deliberately execution-agnostic: callers provide a trusted
executor. It never discovers or executes tools from task payloads. Every task
is checkpointed before dispatch; a process crash leaves it `uncertain` on the
next run and it is never replayed automatically.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable, Iterable


class GraphError(ValueError):
    pass


class TaskWaiting(Exception):
    """Executor signal: the task needs a human decision (e.g. an approval).

    The task is parked as ``waiting`` (never retried automatically) and its
    dependants are blocked until the run is explicitly resumed.
    """


class TaskCancelled(Exception):
    """Executor signal: the task was cancelled (operator stop or budget)."""


TERMINAL = {"succeeded", "failed", "blocked", "cancelled", "uncertain", "waiting"}
_HALTING = ("failed", "blocked", "cancelled", "waiting")


def validate_graph(tasks: Iterable[dict]) -> list[dict]:
    rows = [dict(t) for t in tasks]
    if not rows:
        raise GraphError("المخطط لازم يحتوي على مهمة واحدة على الأقل.")
    by_id: dict[str, dict] = {}
    for task in rows:
        tid = str(task.get("id", "")).strip()
        if not tid or tid in by_id:
            raise GraphError(f"معرّف مهمة فارغ أو مكرر: {tid!r}")
        deps = task.get("depends_on", [])
        if not isinstance(deps, list) or any(not isinstance(x, str) for x in deps):
            raise GraphError(f"depends_on غير صالح للمهمة {tid}")
        if tid in deps:
            raise GraphError(f"المهمة {tid} تعتمد على نفسها.")
        task["id"], task["depends_on"] = tid, list(dict.fromkeys(deps))
        by_id[tid] = task
    for tid, task in by_id.items():
        missing = set(task["depends_on"]) - by_id.keys()
        if missing:
            raise GraphError(f"اعتماديات غير موجودة للمهمة {tid}: {sorted(missing)}")
    visiting, visited = set(), set()
    def visit(tid: str) -> None:
        if tid in visiting:
            raise GraphError("المخطط يحتوي على دورة اعتماد.")
        if tid in visited:
            return
        visiting.add(tid)
        for dep in by_id[tid]["depends_on"]:
            visit(dep)
        visiting.remove(tid)
        visited.add(tid)
    for tid in by_id:
        visit(tid)
    return rows


class OrchestrationStore:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=20, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=20000")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS orchestration_runs(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, status TEXT NOT NULL,
          created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS orchestration_tasks(
          run_id TEXT NOT NULL, task_id TEXT NOT NULL, payload TEXT NOT NULL,
          deps TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
          result TEXT, error TEXT, started_at REAL, finished_at REAL,
          PRIMARY KEY(run_id, task_id));
        CREATE INDEX IF NOT EXISTS idx_orch_tasks_status ON orchestration_tasks(run_id,status);
        """)
        self.db.commit()

    def create(self, name: str, tasks: list[dict]) -> str:
        tasks = validate_graph(tasks)
        rid, now = uuid.uuid4().hex, time.time()
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.execute("INSERT INTO orchestration_runs VALUES (?,?,?,?,?)",
                                (rid, name, "ready", now, now))
                for task in tasks:
                    payload = {k: v for k, v in task.items() if k not in ("id", "depends_on")}
                    self.db.execute("INSERT INTO orchestration_tasks"
                                    "(run_id,task_id,payload,deps,status) VALUES (?,?,?,?, 'pending')",
                                    (rid, task["id"], json.dumps(payload, ensure_ascii=False),
                                     json.dumps(task["depends_on"])))
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise
        return rid

    def get(self, run_id: str) -> dict | None:
        with self.lock:
            run = self.db.execute("SELECT * FROM orchestration_runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                return None
            tasks = self.db.execute("SELECT * FROM orchestration_tasks WHERE run_id=? ORDER BY rowid",
                                    (run_id,)).fetchall()
        result = []
        for row in tasks:
            d = dict(row)
            d["payload"] = json.loads(d["payload"])
            d["depends_on"] = json.loads(d.pop("deps"))
            d["result"] = json.loads(d["result"]) if d["result"] else None
            result.append(d)
        return {**dict(run), "tasks": result}

    def set_task(self, run_id: str, task_id: str, status: str, *, result: Any = None,
                 error: str | None = None, attempts: int | None = None,
                 started_at: float | None = None, finished_at: float | None = None) -> None:
        values, params = ["status=?"], [status]
        for key, val in (("result", json.dumps(result, ensure_ascii=False, default=str) if result is not None else None),
                         ("error", error), ("attempts", attempts), ("started_at", started_at),
                         ("finished_at", finished_at)):
            if val is not None:
                values.append(f"{key}=?"); params.append(val)
        params.extend([run_id, task_id])
        with self.lock:
            self.db.execute(f"UPDATE orchestration_tasks SET {','.join(values)} WHERE run_id=? AND task_id=?", params)
            self.db.execute("UPDATE orchestration_runs SET updated_at=? WHERE id=?", (time.time(), run_id))
            self.db.commit()

    def set_run_status(self, run_id: str, status: str) -> None:
        with self.lock:
            self.db.execute("UPDATE orchestration_runs SET status=?,updated_at=? WHERE id=?",
                            (status, time.time(), run_id)); self.db.commit()

    def resolve_uncertain(self, run_id: str, task_id: str, *, succeeded: bool,
                          result: Any = None, reason: str = "قرار مشغل") -> None:
        current = self.get(run_id)
        if not current or not any(t["task_id"] == task_id and t["status"] == "uncertain" for t in current["tasks"]):
            raise GraphError("المهمة ليست في حالة uncertain.")
        self.set_task(run_id, task_id, "succeeded" if succeeded else "pending",
                      result=result, error=None if succeeded else reason,
                      finished_at=time.time())

    def reopen(self, run_id: str, statuses: Iterable[str] = ("failed", "blocked", "waiting", "cancelled")) -> list[str]:
        """Return halted tasks to ``pending`` so a resumed run can retry them.

        ``succeeded`` and ``uncertain`` tasks are never touched: finished work is
        not repeated, and uncertain effects still need an explicit decision.
        """
        wanted = set(statuses) - {"succeeded", "uncertain", "running"}
        state = self.get(run_id)
        if not state:
            raise GraphError("تشغيل غير موجود.")
        reopened = []
        with self.lock:
            for task in state["tasks"]:
                if task["status"] in wanted:
                    self.db.execute(
                        "UPDATE orchestration_tasks SET status='pending',attempts=0,error=NULL,"
                        "finished_at=NULL WHERE run_id=? AND task_id=?", (run_id, task["task_id"]))
                    reopened.append(task["task_id"])
            if reopened:
                self.db.execute("UPDATE orchestration_runs SET status='ready',updated_at=? WHERE id=?",
                                (time.time(), run_id))
            self.db.commit()
        return reopened

    def list_runs(self, limit: int = 50) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT id,name,status,created_at,updated_at FROM orchestration_runs "
                "ORDER BY updated_at DESC LIMIT ?", (max(1, min(int(limit), 500)),)).fetchall()
            return [dict(r) for r in rows]

    def close(self) -> None:
        with self.lock:
            self.db.close()


class Orchestrator:
    """Runs ready DAG nodes concurrently while preserving durable checkpoints."""
    def __init__(self, path: str | Path):
        self.store = OrchestrationStore(path)

    def create(self, name: str, tasks: list[dict]) -> str:
        return self.store.create(name, tasks)

    def run(self, run_id: str, executor: Callable[[dict, dict[str, Any]], Any],
            *, max_workers: int = 3, max_attempts: int = 1) -> dict:
        if not 1 <= max_workers <= 16 or not 1 <= max_attempts <= 5:
            raise ValueError("حدود التوازي والمحاولات خارج النطاق المسموح.")
        state = self.store.get(run_id)
        if not state:
            raise GraphError("تشغيل غير موجود.")
        # Any running task at entry belongs to a previous interrupted process.
        for task in state["tasks"]:
            if task["status"] == "running":
                self.store.set_task(run_id, task["task_id"], "uncertain",
                                    error="انقطاع أثناء التنفيذ؛ يلزم حسم صريح.", finished_at=time.time())
        state = self.store.get(run_id)
        if any(t["status"] == "uncertain" for t in state["tasks"]):
            self.store.set_run_status(run_id, "needs_review")
            return self.store.get(run_id)
        tasks = {t["task_id"]: t for t in state["tasks"]}
        active: dict[Any, str] = {}
        values = {tid: t["result"] for tid, t in tasks.items() if t["status"] == "succeeded"}
        self.store.set_run_status(run_id, "running")
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="uaa-task") as pool:
            while True:
                state = self.store.get(run_id)
                tasks = {t["task_id"]: t for t in state["tasks"]}
                # Mark descendants of failed/blocked tasks as blocked.
                changed = True
                while changed:
                    changed = False
                    for tid, t in tasks.items():
                        if t["status"] != "pending":
                            continue
                        if any(tasks[d]["status"] in _HALTING for d in t["depends_on"]):
                            self.store.set_task(run_id, tid, "blocked", error="اعتمادية سابقة لم تنجح.", finished_at=time.time())
                            changed = True
                    if changed:
                        state = self.store.get(run_id); tasks = {t["task_id"]: t for t in state["tasks"]}
                # Dispatch only tasks whose complete dependency set succeeded.
                for tid, t in tasks.items():
                    if len(active) >= max_workers:
                        break
                    if t["status"] == "pending" and all(tasks[d]["status"] == "succeeded" for d in t["depends_on"]):
                        started, attempts = time.time(), int(t["attempts"]) + 1
                        self.store.set_task(run_id, tid, "running", attempts=attempts, started_at=started)
                        payload = {"id": tid, **t["payload"], "depends_on": t["depends_on"]}
                        dep_values = {d: values.get(d) for d in t["depends_on"]}
                        active[pool.submit(executor, payload, dep_values)] = tid
                if not active:
                    latest = self.store.get(run_id)
                    statuses = [t["status"] for t in latest["tasks"]]
                    if all(s in TERMINAL for s in statuses):
                        if all(s == "succeeded" for s in statuses):
                            final = "succeeded"
                        elif "waiting" in statuses and not any(s in ("failed", "cancelled") for s in statuses):
                            final = "waiting"
                        else:
                            final = "completed_with_issues"
                        self.store.set_run_status(run_id, final)
                    else:
                        self.store.set_run_status(run_id, "stalled")
                    return self.store.get(run_id)
                done, _ = wait(tuple(active), return_when=FIRST_COMPLETED)
                for future in done:
                    tid = active.pop(future)
                    try:
                        result = future.result()
                        # Ensure result is JSON-persistable before marking success.
                        encoded = json.dumps(result, ensure_ascii=False, default=str)
                        value = json.loads(encoded)
                        values[tid] = value
                        self.store.set_task(run_id, tid, "succeeded", result=value, finished_at=time.time())
                    except TaskWaiting as exc:
                        self.store.set_task(run_id, tid, "waiting", error=str(exc), finished_at=time.time())
                    except TaskCancelled as exc:
                        self.store.set_task(run_id, tid, "cancelled", error=str(exc), finished_at=time.time())
                    except Exception as exc:
                        current = self.store.get(run_id)
                        row = next(t for t in current["tasks"] if t["task_id"] == tid)
                        if int(row["attempts"]) < max_attempts:
                            self.store.set_task(run_id, tid, "pending", error=f"{type(exc).__name__}: {exc}")
                        else:
                            self.store.set_task(run_id, tid, "failed", error=f"{type(exc).__name__}: {exc}", finished_at=time.time())

    def reopen(self, run_id: str, statuses: Iterable[str] = ("failed", "blocked", "waiting", "cancelled")) -> list[str]:
        return self.store.reopen(run_id, statuses)

    def list_runs(self, limit: int = 50) -> list[dict]:
        return self.store.list_runs(limit)

    def close(self) -> None:
        self.store.close()
