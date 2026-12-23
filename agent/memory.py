"""Memory: SQLite + FTS5. Every fact carries source, timestamp, confidence."""
from __future__ import annotations

import json
import re
import sqlite3
import time
import threading
from functools import wraps
from pathlib import Path

def _locked(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


SCHEMA = """
CREATE TABLE IF NOT EXISTS facts(
  id INTEGER PRIMARY KEY, text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'user',
  confidence REAL NOT NULL DEFAULT 1.0, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(text, content='facts', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
  INSERT INTO facts_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
  INSERT INTO facts_fts(facts_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, role TEXT NOT NULL, content TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS prefs(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS imported_turns(
  turn_id TEXT PRIMARY KEY, conversation_id INTEGER NOT NULL,
  provider TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS reminders(
  id INTEGER PRIMARY KEY, text TEXT NOT NULL, due_at REAL NOT NULL,
  done INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY, text TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY, notification_key TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL, text TEXT NOT NULL, related_reminder_id INTEGER,
  created_at REAL NOT NULL, acked_at REAL);
CREATE INDEX IF NOT EXISTS idx_notifications_pending
  ON notifications(acked_at, created_at);
"""


class Memory:
    def _embedding_leaves(self) -> bool:
        """هل التضمين بيبعت النص بره الجهاز؟"""
        from .routes import is_local_host
        host = getattr(self.embedder, "host", "")
        if not host:
            return False          # hash-fallback: محلي
        return not is_local_host(host)

    def __init__(self, db_path: str | Path, embedder=None, grade: str = "no_train"):
        from .embeddings import HashEmbedder
        self.embedder = embedder or HashEmbedder()
        self.grade = grade
        self.path = str(db_path)      # مسار الملف: للسعة والأرشيف
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=15000")
        self.db.executescript(SCHEMA)
        self._migrate_v2()
        self._migrate_v3()
        self._migrate_v4()
        self.db.commit()
        self._vec_cache = None
        self._last_backfill = 0.0
        # هل نجح تضمين حقيقي مرة؟ التمييز مهم: «ضعيف من الأول» مش زي
        # «كان شغال ووقع». الأول بيتقال مرة عند البدء، والتاني بيتبلّغ عنه.
        try:
            self._ever_embedded = self.get_pref("embed_ok_once", "") == "1"
        except Exception:
            self._ever_embedded = False

    def _migrate_v2(self) -> None:
        """Semantic memory v2 migration: additive columns, zero fact loss."""
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(facts)")}
        additions = {
            "embedding": "ALTER TABLE facts ADD COLUMN embedding BLOB",
            "embed_model": "ALTER TABLE facts ADD COLUMN embed_model TEXT DEFAULT ''",
            "origin": "ALTER TABLE facts ADD COLUMN origin TEXT DEFAULT ''",
            "status": "ALTER TABLE facts ADD COLUMN status TEXT DEFAULT 'active'",
            "supersedes": "ALTER TABLE facts ADD COLUMN supersedes INTEGER",
        }
        for col, ddl in additions.items():
            if col not in cols:
                self.db.execute(ddl)
        self.db.execute("""CREATE TABLE IF NOT EXISTS contradictions(
          id INTEGER PRIMARY KEY, fact_a INTEGER NOT NULL, fact_b INTEGER NOT NULL,
          reason TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
          created_at REAL NOT NULL, UNIQUE(fact_a, fact_b))""")
        self.db.execute("PRAGMA user_version=2")

    def _migrate_v3(self) -> None:
        """v1.0.3: conversations + soft-deleted facts (additive, no loss)."""
        self.db.execute("""CREATE TABLE IF NOT EXISTS conversations(
          id INTEGER PRIMARY KEY, title TEXT NOT NULL DEFAULT 'محادثة',
          created_at REAL NOT NULL, updated_at REAL NOT NULL,
          deleted_at REAL)""")
        mcols = {r[1] for r in self.db.execute("PRAGMA table_info(messages)")}
        if "conversation_id" not in mcols:
            self.db.execute(
                "ALTER TABLE messages ADD COLUMN conversation_id INTEGER")
        fcols = {r[1] for r in self.db.execute("PRAGMA table_info(facts)")}
        if "deleted_at" not in fcols:
            self.db.execute("ALTER TABLE facts ADD COLUMN deleted_at REAL")
        # Legacy messages belong to a default conversation.
        if self.db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0:
            now = time.time()
            cur = self.db.execute(
                "INSERT INTO conversations(title, created_at, updated_at)"
                " VALUES ('المحادثة الرئيسية', ?, ?)", (now, now))
            self.db.execute(
                "UPDATE messages SET conversation_id=? WHERE conversation_id IS NULL",
                (int(cur.lastrowid),))
        self.db.execute("PRAGMA user_version=3")

    def _migrate_v4(self) -> None:
        """v1.0.8: زمنان لكل حقيقة — امتى حصلت، وامتى اتسجلت.

        ``created_at`` هو وقت التسجيل، وهو اللي بيفضل مرجع الترتيب. الجديد
        ``observed_at`` هو وقت الحاجة نفسها في العالم، وافتراضيه = وقت التسجيل
        حتى لا تتغيّر دلالة الصفوف القديمة.
        """
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(facts)")}
        if "observed_at" not in cols:
            self.db.execute("ALTER TABLE facts ADD COLUMN observed_at REAL")
        # الصفوف اللي اتسجلت قبل الترحيل، أو اللي اتسجلت بلا زمن ملاحظة:
        # زمن الملاحظة = زمن التسجيل، حتى لا تتغيّر دلالة صف قديم بصمت.
        self.db.execute(
            "UPDATE facts SET observed_at=created_at WHERE observed_at IS NULL")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS idx_facts_observed ON facts(observed_at)")
        self.db.execute("PRAGMA user_version=4")

    def _effective_embed_model(self) -> str:
        """Label of the vectors the embedder *actually* just produced.

        A hash fallback is labelled ``hash-fallback`` even when an Ollama
        model is configured, so vectors from different spaces are never
        mixed under one name (§5.3).
        """
        if getattr(self.embedder, "last_fallback", False):
            return "hash-fallback"
        name = getattr(self.embedder, "name", "hash-fallback")
        return name.removesuffix(" (unverified)")

    # -- facts -------------------------------------------------------------
    @_locked
    def remember(self, text: str, source: str = "user", confidence: float = 1.0,
                 origin: str = "", supersedes: int | None = None,
                 observed_at: float | None = None) -> int:
        from .embeddings import pack
        now = time.time()
        if self.grade == "private" and self._embedding_leaves():
            # محتوى خاص ومحرك التضمين بره الجهاز: مفيش إرسال. النص بيتسجل،
            # والمتجه بيتحط في الطابور لحد ما يبقى فيه محرك محلي.
            blob, model = None, ""
            self._pending_local = True
        else:
          try:
            blob = pack(self.embedder.embed(text))
            model = self._effective_embed_model()
          except Exception:
            blob, model = None, ""
        cur = self.db.execute(
            "INSERT INTO facts(text, source, confidence, created_at, updated_at,"
            " embedding, embed_model, origin, status, supersedes, observed_at)"
            " VALUES (?,?,?,?,?,?,?,?, 'active', ?, ?)",
            (text, source, confidence, now, now, blob, model, origin, supersedes,
             float(observed_at) if observed_at else now))
        self._vec_cache = None
        fid = int(cur.lastrowid)
        if model and model != "hash-fallback":
            self.note_embedding_success()
        if supersedes:
            self.db.execute("UPDATE facts SET status='superseded', updated_at=? WHERE id=?",
                            (now, supersedes))
        self.db.commit()
        self._detect_contradictions(fid, text)
        return fid

    _NEG = ("مش ", "لا ", "ليس", "غير ", "ما ", "not ", "no ", "never", "isn't", "is not")

    def _detect_contradictions(self, fid: int, text: str,
                               window: int = 400) -> list[dict]:
        """Flag likely contradictions: high overlap, opposite polarity."""
        found = []
        mine = set(re.findall(r"[\w\u0600-\u06FF]+", text.lower()))
        # مسح كل الحقائق في كل كتابة كان بيكبر مع المخزن: بنقارن بآخر نافذة.
        rows_limit = window
        neg_mine = any(n in text.lower() for n in self._NEG)
        for row in self.db.execute(
                "SELECT id, text FROM facts WHERE id<>? AND status='active'"
                " ORDER BY id DESC LIMIT ?", (fid, rows_limit)):
            other = set(re.findall(r"[\w\u0600-\u06FF]+", row["text"].lower()))
            if not mine or not other:
                continue
            overlap = len(mine & other) / max(1, min(len(mine), len(other)))
            neg_other = any(n in row["text"].lower() for n in self._NEG)
            if overlap >= 0.6 and neg_mine != neg_other:
                a, b = sorted((fid, int(row["id"])))
                self.db.execute(
                    "INSERT OR IGNORE INTO contradictions(fact_a, fact_b, reason, created_at)"
                    " VALUES (?,?,?,?)",
                    (a, b, f"تشابه {overlap:.0%} مع نفي متعاكس", time.time()))
                found.append({"fact_a": a, "fact_b": b})
        self.db.commit()
        return found

    @_locked
    def contradictions(self, status: str = "open") -> list[dict]:
        rows = self.db.execute(
            "SELECT c.*, fa.text AS text_a, fb.text AS text_b FROM contradictions c"
            " JOIN facts fa ON fa.id=c.fact_a JOIN facts fb ON fb.id=c.fact_b"
            " WHERE c.status=? ORDER BY c.id DESC", (status,)).fetchall()
        return [dict(r) for r in rows]

    @_locked
    def resolve_contradiction(self, cid: int, keep_fact_id: int) -> bool:
        row = self.db.execute("SELECT * FROM contradictions WHERE id=?", (cid,)).fetchone()
        if not row or keep_fact_id not in (row["fact_a"], row["fact_b"]):
            return False
        loser = row["fact_b"] if keep_fact_id == row["fact_a"] else row["fact_a"]
        now = time.time()
        self.db.execute("UPDATE facts SET status='superseded', updated_at=? WHERE id=?",
                        (now, loser))
        self.db.execute("UPDATE contradictions SET status='resolved' WHERE id=?", (cid,))
        self.db.commit()
        return True

    @_locked
    def provenance(self, fact_id: int) -> dict | None:
        row = self.db.execute("SELECT id,text,source,confidence,created_at,updated_at,"
                              "embed_model,origin,status,supersedes FROM facts WHERE id=?",
                              (fact_id,)).fetchone()
        if not row:
            return None
        out = dict(row)
        out["contradictions"] = [dict(r) for r in self.db.execute(
            "SELECT * FROM contradictions WHERE fact_a=? OR fact_b=?",
            (fact_id, fact_id))]
        return out

    @_locked
    def backfill_embeddings(self, limit: int = 500) -> int:
        """Fill only missing vectors, labelled with the effective model.

        ونفس قاعدة الخصوصية: محتوى خاص + محرك تضمين بره الجهاز = مفيش تعبئة.
        """
        from .embeddings import pack
        if self.grade == "private" and self._embedding_leaves():
            return 0
        rows = self.db.execute(
            "SELECT id, text FROM facts WHERE embedding IS NULL "
            "OR embed_model IS NULL OR embed_model='' LIMIT ?",
            (max(1, min(int(limit), 5000)),)).fetchall()
        for row in rows:
            vec = self.embedder.embed(row["text"])
            self.db.execute("UPDATE facts SET embedding=?, embed_model=? WHERE id=?",
                            (pack(vec), self._effective_embed_model(), row["id"]))
        self.db.commit()
        if rows:
            self._vec_cache = None   # متجهات جديدة = مصفوفة جديدة
        return len(rows)

    @_locked
    def reindex_embeddings(self, batch_size: int = 100,
                           max_batches: int | None = None) -> dict:
        """Re-embed facts whose vectors are missing or from another model.

        Batched with a commit per batch so a crash loses at most one
        batch. If a configured Ollama model is unreachable and the
        embedder falls back to hashing, the reindex aborts *without*
        overwriting existing model vectors with hash vectors.
        """
        from .embeddings import pack
        batch_size = max(1, min(int(batch_size), 500))
        configured = getattr(self.embedder, "configured_name",
                             getattr(self.embedder, "name", "hash-fallback"))
        processed = updated = batches = 0
        model = ""
        while max_batches is None or batches < max(1, int(max_batches)):
            # Probe with the first candidate to learn the effective model.
            rows = self.db.execute(
                "SELECT id, text, embed_model, embedding FROM facts "
                "WHERE status='active' ORDER BY id").fetchall()
            todo = []
            for row in rows:
                if row["embedding"] is None or not row["embed_model"]:
                    todo.append(row)
                elif model and row["embed_model"] != model:
                    todo.append(row)
                elif not model and row["embed_model"] != configured:
                    todo.append(row)
            if not todo:
                break
            batch = todo[:batch_size]
            for row in batch:
                vec = self.embedder.embed(row["text"])
                effective = self._effective_embed_model()
                if effective == "hash-fallback" and configured != "hash-fallback":
                    self.db.rollback()
                    return {"processed": processed, "updated": updated,
                            "batches": batches, "model": effective,
                            "remaining": len(todo),
                            "aborted": "embedding model unreachable; "
                                       "hash-fallback would overwrite model "
                                       "vectors, so nothing was reindexed"}
                model = effective
                if row["embed_model"] == model and row["embedding"] is not None:
                    continue
                self.db.execute(
                    "UPDATE facts SET embedding=?, embed_model=? WHERE id=?",
                    (pack(vec), model, row["id"]))
                updated += 1
                processed += 1
            self.db.commit()
            batches += 1
            if len(todo) <= batch_size:
                break
        remaining = 0
        if model:
            remaining = int(self.db.execute(
                "SELECT COUNT(*) FROM facts WHERE status='active' AND "
                "(embedding IS NULL OR embed_model IS NULL OR embed_model='' "
                "OR embed_model<>?)", (model,)).fetchone()[0])
        return {"processed": processed, "updated": updated,
                "batches": batches, "model": model or configured,
                "remaining": remaining}

    # -- مصفوفة المتجهات: بناء واحد، واستعلام بالمصفوفة ------------
    def _vector_matrix(self):
        """يبني (ids, matrix) مرة، ويعيد استخدامه لحد أول كتابة.

        المعنى: البحث على ١٠ آلاف حقيقة مايقراش ١٠ آلاف صف بايثون كل مرة.
        لو numpy غايبة، بيرجع None والسقوط لطريق بايثون المحسوب بالحد.
        """
        from .embeddings import unpack
        model = self._effective_embed_model()
        try:
            import numpy as np
        except Exception:
            return None
        if self._vec_cache is not None and self._vec_cache.get("model") == model:
            return self._vec_cache
        rows = self.db.execute(
            "SELECT id, embedding FROM facts WHERE status='active'"
            " AND deleted_at IS NULL AND embed_model=? AND embedding IS NOT NULL",
            (model,)).fetchall()
        ids, vecs = [], []
        for r in rows:
            v = unpack(r["embedding"])
            if v:
                ids.append(int(r["id"]))
                vecs.append(v)
        if not ids:
            self._vec_cache = {"model": model, "ids": [], "mat": None, "dim": 0}
            return self._vec_cache
        mat = np.asarray(vecs, dtype="float32")
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        mat = mat / norms
        self._vec_cache = {"model": model, "ids": ids, "mat": mat, "dim": mat.shape[1]}
        return self._vec_cache

    def _vector_top(self, qvec: list[float], k: int = 50) -> list[int]:
        cache = self._vector_matrix()
        if not cache or not cache.get("mat") is not None or not qvec:
            return []
        import numpy as np
        if cache["dim"] != len(qvec):
            return []
        q = np.asarray(qvec, dtype="float32")
        n = float(np.linalg.norm(q)) or 1.0
        sims = cache["mat"] @ (q / n)
        idx = np.argsort(-sims)[:k]
        out = []
        for i in idx:
            if float(sims[i]) > 0.05:
                out.append(cache["ids"][int(i)])
        return out

    # -- حالة الاسترجاع: بصراحة، وللمستخدم ------------------------
    def pending_reindex(self) -> int:
        """حقائق متجهاتها غايبة أو من موديل تاني = طابور إعادة فهرسة.

        والمحرك واقع: الرقم مش طابور حقيقي، فبيرجع ٠ بدل ما يعدّ كل حاجة
        كأنها ناقصة — العدّ الكداب بيوهم المستخدم إن فيه شغل بيتعمل.
        """
        if getattr(self.embedder, "last_fallback", False):
            return 0
        model = self._effective_embed_model()
        row = self.db.execute(
            "SELECT COUNT(*) FROM facts WHERE status='active' AND deleted_at IS NULL"
            " AND (embedding IS NULL OR embed_model IS NULL OR embed_model=''"
            " OR embed_model<>?)", (model,)).fetchone()
        return int(row[0]) if row else 0

    def note_embedding_success(self) -> None:
        if not self._ever_embedded:
            self._ever_embedded = True
            try:
                self.set_pref("embed_ok_once", "1")
            except Exception:
                pass

    def recall_state(self) -> dict:
        """هل الاسترجاع ضعيف؟ وليه؟ وكام حقيقة مستنية الفهرسة؟

        «ضعيف» تعني: كان فيه تضمين حقيقي ووقع. مش «مفيش محرك من الأول» —
        ده بيتقال مرة عند البدء، مش كل رد.
        """
        degraded = bool(getattr(self.embedder, "last_fallback", False)) \
            and bool(getattr(self, "_ever_embedded", False))
        pending = self.pending_reindex()
        if degraded:
            why = "hash-fallback"
            line = ("الاسترجاع ضعيف دلوقتي: المحرك مش متاح، فالبحث شغال "
                    "بالكلمات والتضمين البديل. الحقائق الجديدة في طابور "
                    f"الفهرسة ({pending}) وهتتفهرس لما المحرك يرجع.")
        elif pending:
            why = "pending"
            line = (f"{pending} حقيقة مستنية الفهرسة — هتتحسن لما تكتمل.")
        else:
            why = ""
            line = ""
        return {"degraded": degraded, "why": why, "pending_reindex": pending,
                "line": line}

    def process_reindex(self, limit: int = 200) -> int:
        """ينفّذ جزءًا من طابور إعادة الفهرسة. بيرجع عدد اللي اتعمل.

        مابيشتغلش والمحرك واقع: الكتابة بمتجه بديل بتستبدل متجهًا سليمًا
        بمتجه أضعف، وده تدهور صامت في الذاكرة. الطابور بيستنى.
        """
        from .embeddings import pack
        if getattr(self.embedder, "last_fallback", False):
            return 0
        if self.grade == "private" and self._embedding_leaves():
            return 0
        model = self._effective_embed_model()
        rows = self.db.execute(
            "SELECT id, text FROM facts WHERE status='active' AND deleted_at IS NULL"
            " AND (embedding IS NULL OR embed_model IS NULL OR embed_model=''"
            " OR embed_model<>?) LIMIT ?", (model, max(1, int(limit)))).fetchall()
        done = 0
        for r in rows:
            try:
                vec = self.embedder.embed(r["text"])
            except Exception:
                break
            self.db.execute("UPDATE facts SET embedding=?, embed_model=? WHERE id=?",
                            (pack(vec), self._effective_embed_model(), r["id"]))
            done += 1
        if done:
            self.db.commit()
            self._vec_cache = None
        return done

    @_locked
    # -- capacity and archive (plan phase 6) --------------------------------
    def capacity(self) -> dict:
        """قد إيه الذاكرة كبرت، وإيه أكبر بند فيها."""
        rows = self.db.execute(
            "SELECT status, COUNT(*) AS n FROM facts GROUP BY status").fetchall()
        by_status = {r["status"]: int(r["n"]) for r in rows}
        try:
            size = Path(self.path).stat().st_size
        except (OSError, AttributeError):
            size = 0
        return {"facts": sum(by_status.values()), "by_status": by_status,
                "bytes": size,
                "archive_dir": str(Path(self.path).parent / "archive")}

    def archive_facts(self, older_than_days: int = 365,
                      limit: int = 5000) -> dict:
        """أرشفة الحقائق القديمة لملف بارد — أرشفة، مش حذف.

        الحقائق القديمة بتتكتب JSONL في ``<data>/archive`` وبعدين بتتحول
        ``archived`` فما بترجعش في البحث، وبتفضل موجودة لو احتجناها.
        """
        cutoff = time.time() - older_than_days * 86400
        rows = self.db.execute(
            "SELECT id, text, source, confidence, created_at, updated_at,"
            " observed_at, origin FROM facts WHERE status='active'"
            " AND deleted_at IS NULL AND observed_at < ?"
            " ORDER BY observed_at LIMIT ?", (cutoff, int(limit))).fetchall()
        if not rows:
            return {"archived": 0, "path": "", "cutoff": cutoff}
        folder = Path(self.path).parent / "archive"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("facts-%s.jsonl" % time.strftime("%Y-%m"))
        with open(path, "a", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
        ids = [int(row["id"]) for row in rows]
        self.db.executemany(
            "UPDATE facts SET status='archived', updated_at=? WHERE id=?",
            [(time.time(), fid) for fid in ids])
        self.db.commit()
        self._vec_cache = None
        return {"archived": len(ids), "path": str(path), "cutoff": cutoff}

    def search_facts(self, query: str, limit: int = 10) -> list[dict]:
        """Hybrid search v2: FTS5 lexical + embedding cosine, RRF-merged."""
        from .embeddings import cosine, unpack
        # الفهرسة مش في المسار الساخن: مرة كل ٣٠ ثانية بالكتير.
        now_ts = time.time()
        if now_ts - getattr(self, "_last_backfill", 0.0) > 30.0:
            self._last_backfill = now_ts
            try:
                self.backfill_embeddings()
            except Exception:
                pass
        q = " ".join(f'"{w}"' for w in query.split() if w) or '""'
        try:
            fts = [int(r[0]) for r in self.db.execute(
                "SELECT rowid FROM facts_fts WHERE facts_fts MATCH ? ORDER BY rank LIMIT 50",
                (q,))]
        except sqlite3.OperationalError:
            fts = []
        qvec = []
        if not (self.grade == "private" and self._embedding_leaves()):
            try:
                qvec = self.embedder.embed(query)
            except Exception:
                pass
        qmodel = self._effective_embed_model() if qvec else ""
        scored = []
        vec_rank = self._vector_top(qvec, 50) if qvec else []
        for row in (() if vec_rank or not qvec else self.db.execute(
                "SELECT id, embedding, embed_model FROM facts "
                "WHERE status='active' AND deleted_at IS NULL")):
            # Never rank across embedding spaces: a stored vector only
            # counts when it came from the same effective model and has
            # the same dimension as the query vector (§5.3). Facts from
            # other models still surface through FTS until reindexed.
            if not qvec or row["embed_model"] != qmodel:
                continue
            vec = unpack(row["embedding"])
            if len(vec) != len(qvec):
                continue
            sim = cosine(qvec, vec)
            if sim > 0.05:
                scored.append((sim, int(row["id"])))
        if qvec and not vec_rank:
            vec_rank = [fid for _sim, fid in sorted(scored, reverse=True)[:50]]
        rrf: dict[int, float] = {}
        for rank, fid in enumerate(fts):
            rrf[fid] = rrf.get(fid, 0) + 1.0 / (60 + rank)
        for rank, fid in enumerate(vec_rank):
            rrf[fid] = rrf.get(fid, 0) + 1.0 / (60 + rank)
        if not rrf:
            rows = self.db.execute(
                "SELECT * FROM facts WHERE text LIKE ? AND status='active'"
                " AND deleted_at IS NULL"
                " ORDER BY created_at DESC LIMIT ?", (f"%{query}%", limit)).fetchall()
            return [{k: v for k, v in dict(r).items() if k != "embedding"} for r in rows]
        ordered = [fid for fid, _ in sorted(rrf.items(), key=lambda kv: -kv[1])][:limit]
        out = []
        for fid in ordered:
            row = self.db.execute(
                "SELECT * FROM facts WHERE id=? AND status='active'"
                " AND deleted_at IS NULL", (fid,)).fetchone()
            if row:
                item = {k: v for k, v in dict(row).items() if k != "embedding"}
                item["score"] = round(rrf[fid], 5)
                out.append(item)
        return out

    @_locked
    def duplicate_candidates(self, threshold: float = 0.9,
                             limit: int = 50) -> list[dict]:
        """بيظهر التكرار، ومابيدمجوش.

        الدمج التلقائي بيمسح فرقًا مقصودًا (نفس الجملة بمعنيين)، وده أسوأ من
        مخزن أكبر شوية. الاقتراح بيتعرض، والقرار للمستخدم.
        """
        import difflib
        rows = self.db.execute(
            "SELECT id, text, observed_at FROM facts WHERE status='active'"
            " AND deleted_at IS NULL ORDER BY id DESC LIMIT 2000").fetchall()
        items = [dict(r) for r in rows]
        out, seen = [], set()
        for i, a in enumerate(items):
            if a["id"] in seen:
                continue
            group = [a["id"]]
            for b in items[i + 1:]:
                if b["id"] in seen:
                    continue
                ratio = difflib.SequenceMatcher(None, a["text"], b["text"]).ratio()
                if ratio >= threshold:
                    group.append(b["id"])
                    seen.add(b["id"])
            if len(group) > 1:
                seen.add(a["id"])
                out.append({"keep": a["id"], "duplicates": group[1:],
                            "text": a["text"][:200], "count": len(group)})
            if len(out) >= limit:
                break
        return out

    def all_facts(self, include_deleted: bool = False) -> list[dict]:
        q = "SELECT * FROM facts" + ("" if include_deleted
                                     else " WHERE deleted_at IS NULL")
        return [{k: v for k, v in dict(r).items() if k != "embedding"}
                for r in self.db.execute(q + " ORDER BY id")]

    @_locked
    def forget(self, fact_id: int) -> bool:
        self._vec_cache = None
        """Soft delete (v1.0.3): hidden from search, restorable."""
        cur = self.db.execute(
            "UPDATE facts SET deleted_at=?, updated_at=? "
            "WHERE id=? AND deleted_at IS NULL",
            (time.time(), time.time(), fact_id))
        self.db.commit()
        return cur.rowcount > 0

    @_locked
    def restore_fact(self, fact_id: int) -> bool:
        self._vec_cache = None
        cur = self.db.execute(
            "UPDATE facts SET deleted_at=NULL, updated_at=? "
            "WHERE id=? AND deleted_at IS NOT NULL", (time.time(), fact_id))
        self.db.commit()
        return cur.rowcount > 0

    @_locked
    def purge_fact(self, fact_id: int) -> bool:
        self._vec_cache = None
        """Hard delete — explicit, never the default path."""
        cur = self.db.execute("DELETE FROM facts WHERE id=?", (fact_id,))
        self.db.commit()
        return cur.rowcount > 0

    # -- conversation ------------------------------------------------------
    @_locked
    def create_conversation(self, title: str = "محادثة جديدة") -> int:
        now = time.time()
        cur = self.db.execute(
            "INSERT INTO conversations(title, created_at, updated_at)"
            " VALUES (?,?,?)", (str(title)[:120] or "محادثة جديدة", now, now))
        self.db.commit()
        return int(cur.lastrowid)

    @_locked
    def list_conversations(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT c.id, c.title, c.created_at, c.updated_at,"
            " (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id)"
            " AS messages FROM conversations c WHERE c.deleted_at IS NULL"
            " ORDER BY c.updated_at DESC LIMIT 100")]

    @_locked
    def delete_conversation(self, conversation_id: int) -> bool:
        cur = self.db.execute(
            "UPDATE conversations SET deleted_at=? WHERE id=?"
            " AND deleted_at IS NULL", (time.time(), int(conversation_id)))
        self.db.commit()
        return cur.rowcount > 0

    @_locked
    def default_conversation(self) -> int:
        row = self.db.execute(
            "SELECT id FROM conversations WHERE deleted_at IS NULL"
            " ORDER BY id LIMIT 1").fetchone()
        return int(row[0]) if row else self.create_conversation("المحادثة الرئيسية")

    @_locked
    def conversation_exists(self, conversation_id) -> bool:
        try:
            cid = int(conversation_id)
        except (TypeError, ValueError):
            return False
        return self.db.execute(
            "SELECT 1 FROM conversations WHERE id=? AND deleted_at IS NULL",
            (cid,)).fetchone() is not None

    @_locked
    def add_message(self, role: str, content: str,
                    conversation_id: int | None = None) -> None:
        cid = int(conversation_id) if conversation_id else self.default_conversation()
        now = time.time()
        self.db.execute(
            "INSERT INTO messages(role, content, created_at, conversation_id)"
            " VALUES (?,?,?,?)", (role, content, now, cid))
        self.db.execute("UPDATE conversations SET updated_at=? WHERE id=?",
                        (now, cid))
        self.db.commit()

    @_locked
    def import_turn(self, turn_id: str, user_text: str, reply: str,
                    provider: str = "", model: str = "",
                    conversation_id: int | None = None) -> dict:
        """Adopt a turn answered off-device into the same conversation (v1.0.7).

        Idempotent by ``turn_id``: replaying the same id writes nothing and
        says so, so a client retrying on a flaky link cannot fork or duplicate
        the history. Both messages land in the normal messages table, which is
        exactly what the agent reads on its next turn.
        """
        turn_id = str(turn_id or "").strip()
        if not turn_id:
            raise ValueError("turn_id مطلوب")
        cid = int(conversation_id) if conversation_id else 0
        if cid and not self.conversation_exists(cid):
            cid = 0
        cid = cid or self.default_conversation()
        now = time.time()
        cur = self.db.execute(
            "INSERT OR IGNORE INTO imported_turns"
            "(turn_id, conversation_id, provider, model, created_at)"
            " VALUES (?,?,?,?,?)",
            (turn_id, cid, str(provider or ""), str(model or ""), now))
        if cur.rowcount == 0:
            row = self.db.execute(
                "SELECT conversation_id FROM imported_turns WHERE turn_id=?",
                (turn_id,)).fetchone()
            self.db.commit()
            return {"imported": False,
                    "conversation_id": int(row[0]) if row else cid}
        self.db.execute(
            "INSERT INTO messages(role, content, created_at, conversation_id)"
            " VALUES ('user',?,?,?)", (user_text, now, cid))
        self.db.execute(
            "INSERT INTO messages(role, content, created_at, conversation_id)"
            " VALUES ('assistant',?,?,?)", (reply, now + 0.001, cid))
        self.db.execute("UPDATE conversations SET updated_at=? WHERE id=?",
                        (now, cid))
        self.db.commit()
        return {"imported": True, "conversation_id": cid}

    @_locked
    def history(self, limit: int = 30,
                conversation_id: int | None = None) -> list[dict]:
        if conversation_id:
            rows = self.db.execute(
                "SELECT role, content, created_at, conversation_id FROM messages"
                " WHERE conversation_id=? ORDER BY id DESC LIMIT ?",
                (int(conversation_id), limit)).fetchall()
        else:
            rows = self.db.execute(
                "SELECT role, content, created_at, conversation_id FROM messages"
                " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in reversed(rows)]

    # -- preferences -------------------------------------------------------
    @_locked
    def set_pref(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO prefs(key, value) VALUES (?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.db.commit()

    @_locked
    def get_pref(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM prefs WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    # -- reminders & tasks ---------------------------------------------------
    @_locked
    def add_reminder(self, text: str, due_at: float) -> int:
        cur = self.db.execute("INSERT INTO reminders(text, due_at, created_at) VALUES (?,?,?)",
                              (text, due_at, time.time()))
        self.db.commit()
        return int(cur.lastrowid)

    @_locked
    def due_reminders(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM reminders WHERE done=0 AND due_at<=? ORDER BY due_at", (now,))]

    @_locked
    def complete_reminder(self, rid: int) -> bool:
        cur = self.db.execute("UPDATE reminders SET done=1 WHERE id=?", (rid,))
        self.db.commit()
        return cur.rowcount > 0

    # -- durable notification outbox ----------------------------------------
    @_locked
    def enqueue_notification(self, key: str, kind: str, text: str,
                             related_reminder_id: int | None = None) -> int | None:
        """Insert once; return its id, or None when the key already exists."""
        cur = self.db.execute(
            "INSERT OR IGNORE INTO notifications(notification_key,kind,text,"
            "related_reminder_id,created_at) VALUES (?,?,?,?,?)",
            (str(key)[:200], str(kind)[:40], str(text)[:8000],
             related_reminder_id, time.time()))
        self.db.commit()
        return int(cur.lastrowid) if cur.rowcount else None

    @_locked
    def pending_notifications(self, limit: int = 100) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT id,kind,text,related_reminder_id,created_at FROM notifications "
            "WHERE acked_at IS NULL ORDER BY id LIMIT ?", (max(1, min(int(limit), 500)),))]

    @_locked
    def ack_notifications(self, ids: list[int]) -> int:
        clean = sorted({int(x) for x in ids if int(x) > 0})[:500]
        if not clean:
            return 0
        placeholders = ",".join("?" for _ in clean)
        now = time.time()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            rows = self.db.execute(
                f"SELECT related_reminder_id FROM notifications WHERE id IN ({placeholders}) "
                "AND acked_at IS NULL", clean).fetchall()
            cur = self.db.execute(
                f"UPDATE notifications SET acked_at=? WHERE id IN ({placeholders}) AND acked_at IS NULL",
                [now, *clean])
            reminder_ids = {int(r["related_reminder_id"]) for r in rows
                            if r["related_reminder_id"] is not None}
            if reminder_ids:
                rem_placeholders = ",".join("?" for _ in reminder_ids)
                self.db.execute(
                    f"UPDATE reminders SET done=1 WHERE id IN ({rem_placeholders})",
                    list(reminder_ids))
            self.db.commit()
            return int(cur.rowcount)
        except Exception:
            self.db.rollback()
            raise

    @_locked
    def add_task(self, text: str) -> int:
        cur = self.db.execute("INSERT INTO tasks(text, created_at) VALUES (?,?)",
                              (text, time.time()))
        self.db.commit()
        return int(cur.lastrowid)

    @_locked
    def list_tasks(self, include_done: bool = False) -> list[dict]:
        q = "SELECT * FROM tasks" + ("" if include_done else " WHERE done=0") + " ORDER BY id"
        return [dict(r) for r in self.db.execute(q)]

    @_locked
    def complete_task(self, tid: int) -> bool:
        cur = self.db.execute("UPDATE tasks SET done=1 WHERE id=?", (tid,))
        self.db.commit()
        return cur.rowcount > 0

    # -- export / import -----------------------------------------------------
    @_locked
    def export_json(self) -> str:
        return json.dumps({
            "facts": self.all_facts(),
            "prefs": {r["key"]: r["value"] for r in self.db.execute("SELECT * FROM prefs")},
            "reminders": [dict(r) for r in self.db.execute("SELECT * FROM reminders")],
            "tasks": [dict(r) for r in self.db.execute("SELECT * FROM tasks")],
        }, ensure_ascii=False, indent=2)

    @_locked
    def import_json(self, data: str) -> dict:
        obj = json.loads(data)
        counts = {}
        for f in obj.get("facts", []):
            self.remember(f["text"], f.get("source", "import"), float(f.get("confidence", 1.0)))
        counts["facts"] = len(obj.get("facts", []))
        for k, v in obj.get("prefs", {}).items():
            self.set_pref(k, v)
        counts["prefs"] = len(obj.get("prefs", {}))
        for r in obj.get("reminders", []):
            self.add_reminder(r["text"], float(r["due_at"]))
        counts["reminders"] = len(obj.get("reminders", []))
        for t in obj.get("tasks", []):
            self.add_task(t["text"])
        counts["tasks"] = len(obj.get("tasks", []))
        return counts

    def close(self) -> None:
        with self._lock:
            self.db.close()
