"""Persistent capability intelligence registry for UAA migration.

The registry records what the runtime actually exposes, the contract for each
capability, and observed execution health. It deliberately does not execute
plugins or widen permissions: discovery and execution remain separate.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS capabilities (
    capability_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'available',
    source TEXT NOT NULL DEFAULT 'builtin',
    version TEXT NOT NULL DEFAULT '1',
    contract_json TEXT NOT NULL DEFAULT '{}',
    approval TEXT NOT NULL DEFAULT 'conditional',
    read_only INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    total_latency_ms REAL NOT NULL DEFAULT 0,
    last_success_at REAL,
    last_failure_at REAL,
    last_error TEXT NOT NULL DEFAULT '',
    first_seen_at REAL NOT NULL,
    last_seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_capabilities_category ON capabilities(category, status);
CREATE INDEX IF NOT EXISTS idx_capabilities_status ON capabilities(status);
"""


class CapabilityRegistry:
    """SQLite-backed registry of runtime capabilities and measured health."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), timeout=15, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def sync_tools(self, specs: dict[str, dict]) -> int:
        """Synchronize actual registered tools; preserve accumulated telemetry."""
        now = time.time()
        rows = []
        for name, spec in specs.items():
            rows.append((
                f"tool:{name}", name, str(spec.get("category", "general")),
                str(spec.get("description", "")), "available", "builtin", "1",
                json.dumps({"parameters": spec.get("parameters", {})},
                           ensure_ascii=False, sort_keys=True),
                str(spec.get("approval", "conditional")),
                int(bool(spec.get("read_only", False))), now, now,
            ))
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self.db.executemany(
                    "INSERT INTO capabilities(capability_id,name,category,description,status,source,version,"
                    "contract_json,approval,read_only,first_seen_at,last_seen_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(capability_id) DO UPDATE SET name=excluded.name,"
                    "category=excluded.category,description=excluded.description,status='available',"
                    "contract_json=excluded.contract_json,approval=excluded.approval,"
                    "read_only=excluded.read_only,last_seen_at=excluded.last_seen_at",
                    rows,
                )
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise
        return len(rows)

    def register_external(self, capability_id: str, *, name: str, category: str,
                          description: str, source: str, version: str = "1",
                          contract: dict | None = None, approval: str = "always",
                          status: str = "discovered") -> None:
        """Record an external capability as discovered, never auto-enable it."""
        if not capability_id or not name or not source:
            raise ValueError("capability_id, name and source are required")
        if status not in {"discovered", "configured", "available", "disabled", "unavailable", "quarantined"}:
            raise ValueError("invalid capability status")
        now = time.time()
        with self._lock:
            self.db.execute(
                "INSERT INTO capabilities(capability_id,name,category,description,status,source,version,"
                "contract_json,approval,read_only,first_seen_at,last_seen_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,0,?,?) "
                "ON CONFLICT(capability_id) DO UPDATE SET name=excluded.name,category=excluded.category,"
                "description=excluded.description,status=excluded.status,source=excluded.source,"
                "version=excluded.version,contract_json=excluded.contract_json,"
                "approval=excluded.approval,last_seen_at=excluded.last_seen_at",
                (capability_id, name, category, description, status, source, version,
                 json.dumps(contract or {}, ensure_ascii=False, sort_keys=True), approval, now, now),
            )
            self.db.commit()

    def sync_skills(self, skills: list) -> int:
        """Index locally installed skills as available guidance capabilities."""
        for skill in skills:
            self.register_external(
                f"skill:{skill.name}", name=skill.name, category="skills",
                description=str(getattr(skill, "description", "")),
                source="local_skill_pack", version="1", status="available",
                approval="none")
        return len(skills)

    def sync_models(self, providers: list) -> int:
        """Record configured model endpoints without claiming they are healthy."""
        count = 0
        for provider in providers:
            model = str(getattr(provider, "model", "") or "").strip()
            name = str(getattr(provider, "name", "") or "").strip()
            if not model or not name:
                continue
            self.register_external(
                f"model:{name}:{model}", name=f"{name}/{model}",
                category="models", description="Configured model endpoint",
                source="provider_config", version="configured", status="configured",
                approval="none")
            count += 1
        return count

    def sync_mcp_servers(self, path: str | Path) -> int:
        """Index registered MCP server definitions as discovered, not trusted."""
        try:
            servers = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        if not isinstance(servers, dict):
            return 0
        count = 0
        for name, entry in servers.items():
            if not isinstance(entry, dict):
                continue
            self.register_external(
                f"mcp-server:{name}", name=str(name), category="mcp",
                description="Registered MCP server; tool contract not yet verified",
                source="local_mcp_registry", version="registered", status="discovered",
                approval="always")
            count += 1
        return count

    def record_result(self, name: str, success: bool, latency_ms: float = 0.0,
                      error: str = "") -> None:
        now = time.time()
        safe_error = str(error)[:1000]
        with self._lock:
            if success:
                self.db.execute(
                    "UPDATE capabilities SET success_count=success_count+1,"
                    "total_latency_ms=total_latency_ms+?,last_success_at=?,last_error='' "
                    "WHERE capability_id=?",
                    (max(0.0, float(latency_ms)), now, f"tool:{name}"),
                )
            else:
                self.db.execute(
                    "UPDATE capabilities SET failure_count=failure_count+1,"
                    "total_latency_ms=total_latency_ms+?,last_failure_at=?,last_error=? "
                    "WHERE capability_id=?",
                    (max(0.0, float(latency_ms)), now, safe_error, f"tool:{name}"),
                )
            self.db.commit()

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str, Any]:
        out = dict(row)
        out["contract"] = json.loads(out.pop("contract_json") or "{}")
        out["read_only"] = bool(out["read_only"])
        attempts = out["success_count"] + out["failure_count"]
        out["attempt_count"] = attempts
        out["success_rate"] = (out["success_count"] / attempts) if attempts else None
        out["average_latency_ms"] = (out["total_latency_ms"] / attempts) if attempts else None
        return out

    def get(self, capability_id: str) -> dict | None:
        with self._lock:
            row = self.db.execute("SELECT * FROM capabilities WHERE capability_id=?",
                                  (capability_id,)).fetchone()
            return self._decode(row) if row else None

    def list(self, *, category: str | None = None, status: str | None = None,
             limit: int = 500) -> list[dict]:
        clauses, args = [], []
        if category:
            clauses.append("category=?"); args.append(category)
        if status:
            clauses.append("status=?"); args.append(status)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._lock:
            rows = self.db.execute(
                f"SELECT * FROM capabilities{where} ORDER BY category,name LIMIT ?",
                (*args, max(1, min(int(limit), 2000))),
            ).fetchall()
            return [self._decode(row) for row in rows]

    def summary(self) -> dict:
        rows = self.list(limit=2000)
        total_success = sum(r["success_count"] for r in rows)
        total_failure = sum(r["failure_count"] for r in rows)
        return {
            "total": len(rows),
            "available": sum(r["status"] == "available" for r in rows),
            "discovered": sum(r["status"] == "discovered" for r in rows),
            "configured": sum(r["status"] == "configured" for r in rows),
            "disabled": sum(r["status"] in {"disabled", "quarantined", "unavailable"} for r in rows),
            "categories": sorted({r["category"] for r in rows}),
            "success_count": total_success,
            "failure_count": total_failure,
            "success_rate": total_success / (total_success + total_failure)
                if total_success + total_failure else None,
        }

    def close(self) -> None:
        with self._lock:
            self.db.close()
