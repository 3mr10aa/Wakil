"""Device pairing, roles and web sessions.

Security model (review 1.0.1 §4.2/4.5, Phase 0):
- Pairing codes are short-lived, single-use and brute-force throttled.
- Every device has a role: ``owner`` > ``trusted`` > ``readonly``.
  Pairing mints ``trusted`` by default; ``owner`` codes are minted only by
  local code paths (first-run wizard / CLI on the owner's machine), never
  by a request parameter on the HTTP API.
- API clients (Android) keep a long-lived Bearer device token; only its
  SHA-256 hash is stored.
- The web UI never sees a device token. It gets a short-lived session id
  in an HttpOnly cookie; only the session hash is stored server-side, so
  logout/expiry/revocation actually kill the session.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
from pathlib import Path

PAIR_TTL = 600
PAIR_ATTEMPT_WINDOW = 600
PAIR_ATTEMPT_LIMIT = 8
# The app's own window (agent/app.py). One row per installation, owner role.
DESKTOP_DEVICE_NAME = "Wakil Desktop"
SESSION_TTL = 12 * 3600  # web sessions: 12h by default

ROLES = ("owner", "trusted", "readonly")
ROLE_RANK = {"readonly": 1, "trusted": 2, "owner": 3}


def normalize_role(role: object) -> str:
    """Unknown/corrupt role values fail safe to the least privilege."""
    return role if role in ROLE_RANK else "readonly"


def role_at_least(role: object, minimum: str) -> bool:
    return ROLE_RANK[normalize_role(role)] >= ROLE_RANK[minimum]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Auth:
    def __init__(self, db_path: str | Path):
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=15000")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS devices(
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL,
          created_at REAL NOT NULL, last_seen REAL, revoked INTEGER DEFAULT 0,
          role TEXT NOT NULL DEFAULT 'trusted');
        CREATE TABLE IF NOT EXISTS pairing(
          code TEXT PRIMARY KEY, expires_at REAL NOT NULL, used INTEGER DEFAULT 0,
          role TEXT NOT NULL DEFAULT 'trusted');
        CREATE TABLE IF NOT EXISTS sessions(
          id INTEGER PRIMARY KEY, session_hash TEXT NOT NULL UNIQUE,
          device_id INTEGER NOT NULL, created_at REAL NOT NULL,
          expires_at REAL NOT NULL, revoked INTEGER DEFAULT 0, last_seen REAL);
        CREATE INDEX IF NOT EXISTS idx_sessions_device ON sessions(device_id);
        CREATE TABLE IF NOT EXISTS push_subs(
          id INTEGER PRIMARY KEY, device_id INTEGER, subscription TEXT NOT NULL,
          created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS pairing_attempts(
          id INTEGER PRIMARY KEY, remote_ip TEXT NOT NULL, attempted_at REAL NOT NULL,
          succeeded INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS idx_pair_attempts_ip_time
          ON pairing_attempts(remote_ip, attempted_at);
        """)
        # Backward-compatible migration for pre-1.0.1 databases: existing
        # devices become 'trusted' (never silently promoted to owner).
        for table in ("devices", "pairing"):
            cols = {r["name"] for r in
                    self.db.execute(f"PRAGMA table_info({table})")}
            if "role" not in cols:
                self.db.execute(
                    f"ALTER TABLE {table} ADD COLUMN role TEXT NOT NULL"
                    " DEFAULT 'trusted'")
        self.db.commit()

    def new_pairing_code(self, role: str = "trusted") -> str:
        """Mint a pairing code. ``role='owner'`` is for local wizard/CLI
        use only; the HTTP API never lets a caller choose the role."""
        if role not in ROLE_RANK:
            raise ValueError(f"دور غير معروف: {role}")
        with self._lock:
            code = f"{secrets.randbelow(1_000_000):06d}"
            now = time.time()
            self.db.execute("DELETE FROM pairing WHERE expires_at<? OR used=1", (now,))
            self.db.execute(
                "INSERT OR REPLACE INTO pairing(code,expires_at,role) VALUES (?,?,?)",
                (code, now + PAIR_TTL, role))
            self.db.commit()
            return code

    def pair(self, code: str, device_name: str, remote_ip: str = "unknown") -> str | None:
        """Consume a valid code; return the device token (API clients)."""
        result = self.pair_device(code, device_name, remote_ip)
        return result["token"] if result else None

    def pair_device(self, code: str, device_name: str,
                    remote_ip: str = "unknown") -> dict | None:
        """Consume a valid code atomically; throttle failed attempts per
        source IP. Returns {token, device_id, role} or None. The role comes
        from the code as minted locally, never from the caller."""
        now = time.time()
        source = (remote_ip or "unknown")[:64]
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                attempts = self.db.execute(
                    "SELECT COUNT(*) AS n FROM pairing_attempts WHERE remote_ip=? AND attempted_at>=?",
                    (source, now - PAIR_ATTEMPT_WINDOW)).fetchone()["n"]
                if attempts >= PAIR_ATTEMPT_LIMIT:
                    self.db.commit()
                    return None
                row = self.db.execute(
                    "SELECT * FROM pairing WHERE code=? AND used=0 AND expires_at>?",
                    (str(code).strip(), now)).fetchone()
                success = row is not None
                self.db.execute(
                    "INSERT INTO pairing_attempts(remote_ip,attempted_at,succeeded) VALUES (?,?,?)",
                    (source, now, 1 if success else 0))
                if not success:
                    self.db.commit()
                    return None
                self.db.execute("UPDATE pairing SET used=1 WHERE code=? AND used=0",
                                (str(code).strip(),))
                role = normalize_role(row["role"]) \
                    if "role" in row.keys() else "trusted"
                token = secrets.token_urlsafe(32)
                cur = self.db.execute(
                    "INSERT INTO devices(name,token_hash,created_at,role)"
                    " VALUES (?,?,?,?)",
                    ((str(device_name or "موبايل")[:120]), _hash(token), now, role))
                self.db.commit()
                return {"token": token, "device_id": cur.lastrowid, "role": role}
            except Exception:
                self.db.rollback()
                raise

    def desktop_device(self) -> dict:
        """The app's own window device: owner role, session-only.

        Created once per installation and reused after that, so the owner's
        device list does not fill with one row per launch. It stores a token
        hash nobody holds, so it can never be used as a Bearer device — only
        the session the desktop window receives can act as it.
        """
        with self._lock:
            row = self.db.execute(
                "SELECT id FROM devices WHERE name=? AND revoked=0 "
                "ORDER BY id LIMIT 1", (DESKTOP_DEVICE_NAME,)).fetchone()
            if row is not None:
                return {"id": int(row["id"]), "role": "owner"}
            now = time.time()
            cur = self.db.execute(
                "INSERT INTO devices(name,token_hash,created_at,role) "
                "VALUES (?,?,?,?)",
                (DESKTOP_DEVICE_NAME, _hash(secrets.token_urlsafe(32)), now,
                 "owner"))
            self.db.commit()
            return {"id": int(cur.lastrowid), "role": "owner"}

    @staticmethod
    def _device_dict(row: sqlite3.Row) -> dict:
        device = dict(row)
        device.pop("token_hash", None)  # hashes never leave the auth layer
        device["role"] = normalize_role(device.get("role"))
        return device

    def verify(self, token: str) -> dict | None:
        if not token or len(token) > 512:
            return None
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM devices WHERE token_hash=? AND revoked=0",
                (_hash(token),)).fetchone()
            if row is None:
                return None
            self.db.execute("UPDATE devices SET last_seen=? WHERE id=?",
                            (time.time(), row["id"]))
            self.db.commit()
            return self._device_dict(row)

    # ---------------------------------------------------------- web sessions
    def create_session(self, device_id: int,
                       ttl_seconds: float = SESSION_TTL) -> str:
        """Create a web session for a device; return the raw session id
        (goes in an HttpOnly cookie). Only its hash is stored."""
        now = time.time()
        raw = secrets.token_urlsafe(32)
        with self._lock:
            self.db.execute(
                "DELETE FROM sessions WHERE expires_at<? OR revoked=1", (now,))
            self.db.execute(
                "INSERT INTO sessions(session_hash,device_id,created_at,"
                "expires_at,last_seen) VALUES (?,?,?,?,?)",
                (_hash(raw), int(device_id), now, now + ttl_seconds, now))
            self.db.commit()
        return raw

    def verify_session(self, raw: str) -> dict | None:
        """Resolve a session cookie to its (non-revoked) device, or None."""
        if not raw or len(raw) > 512:
            return None
        now = time.time()
        with self._lock:
            row = self.db.execute(
                "SELECT d.* FROM sessions s JOIN devices d ON d.id=s.device_id"
                " WHERE s.session_hash=? AND s.revoked=0 AND s.expires_at>?"
                " AND d.revoked=0", (_hash(raw), now)).fetchone()
            if row is None:
                return None
            self.db.execute(
                "UPDATE sessions SET last_seen=? WHERE session_hash=?",
                (now, _hash(raw)))
            self.db.execute("UPDATE devices SET last_seen=? WHERE id=?",
                            (now, row["id"]))
            self.db.commit()
            return self._device_dict(row)

    def revoke_session(self, raw: str) -> bool:
        if not raw or len(raw) > 512:
            return False
        with self._lock:
            cur = self.db.execute(
                "UPDATE sessions SET revoked=1 WHERE session_hash=? AND revoked=0",
                (_hash(raw),))
            self.db.commit()
            return cur.rowcount > 0

    def list_devices(self) -> list[dict]:
        with self._lock:
            devices = []
            for r in self.db.execute("SELECT * FROM devices ORDER BY id"):
                d = {k: r[k] for k in
                     ("id", "name", "created_at", "last_seen", "revoked")}
                d["role"] = normalize_role(r["role"]) \
                    if "role" in r.keys() else "trusted"
                devices.append(d)
            return devices

    def set_role(self, device_id: int, role: str) -> bool:
        """Change a device role (owner-only at the API layer)."""
        if role not in ROLE_RANK:
            raise ValueError(f"دور غير معروف: {role}")
        with self._lock:
            cur = self.db.execute(
                "UPDATE devices SET role=? WHERE id=? AND revoked=0",
                (role, int(device_id)))
            self.db.commit()
            return cur.rowcount > 0

    def revoke(self, device_id: int) -> bool:
        with self._lock:
            cur = self.db.execute("UPDATE devices SET revoked=1 WHERE id=?", (device_id,))
            # Revoking a device kills its web sessions immediately too.
            self.db.execute("UPDATE sessions SET revoked=1 WHERE device_id=?",
                            (device_id,))
            self.db.commit()
            return cur.rowcount > 0

    def save_push_sub(self, device_id: int | None, subscription_json: str) -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO push_subs(device_id,subscription,created_at) VALUES (?,?,?)",
                (device_id, subscription_json, time.time()))
            self.db.commit()

    def close(self) -> None:
        with self._lock:
            self.db.close()
