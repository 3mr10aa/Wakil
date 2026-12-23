"""الفهم: أنواع الغموض، ودفتر الأسئلة، والافتراضات المعلنة.

القاعدة الحاكمة (من تصميم العقل، البند ٢): السؤال مسموح لما التخمين الغلط
بيغيّر أثرًا خارجيًا أو قيمة حاملة. وغير كده: يفترض ويكتب افتراضه.

والقاعدة اللي بتخلّي الأسئلة تقل مع الوقت: **السؤال التالت ممنوع**. أول
مرة ومرة تانية مسموحين؛ بعد كده لازم يبقى الجواب تفضيلًا محفوظًا، أو يمشي
بافتراض معلن. الافتراض المعلن صف في الجدول، مش نية في الكود.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path

#: أنواع الغموض الستة المسموح السؤال فيها، وعلامات كل نوع.
AMBIGUITY: dict[str, tuple[str, tuple[str, ...]]] = {
    "referent": ("المرجع: مين أو إيه بالظبط",
                 ("مين", "أنهي", "أي واحد", "أي ملف", "أي حساب", "which", "who")),
    "scope": ("النطاق: فين لحد فين",
              ("كام", "لحد", "كل", "بعض", "how many", "how much", "range")),
    "unit": ("الوحدة: متر ولا قدم",
             ("متر", "قدم", "كيلو", "جنيه", "دولار", "unit", "meter", "feet")),
    "recipient": ("المستلم: مين ياخد",
                  ("لمين", "لمن", "أبعت لمين", "send to", "recipient", "email to")),
    "time": ("الوقت: امتى بالظبط",
             ("امتى", "أنهي يوم", "الساعة كام", "when", "what time", "which day")),
    "authority": ("الصلاحية: ينفّذ ولا يعرض",
                  ("أنفذ", "أنفّذ", "ولا أعرض", "approve", "execute", "just show")),
}

#: السؤال الثالث ممنوع. الرقم ده هو المفتاح في البوابة.
MAX_ASKS = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS questions(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL,
  asked_at REAL NOT NULL, answer TEXT, answer_source TEXT, answer_at REAL,
  text TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_questions_key ON questions(kind, key);
CREATE TABLE IF NOT EXISTS assumptions(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL,
  reason TEXT NOT NULL, created_at REAL NOT NULL);
"""


def _norm(text: str) -> str:
    t = re.sub(r"[^\w\u0600-\u06FF ]+", " ", (text or "").lower())
    return " ".join(t.split())


def question_key(question: str) -> str:
    """مفتاح التكرار الحرفي: بصمة السؤال كاملًا بعد التطبيع.

    «أول أربع كلمات مرتبة» كانت بتخلي سؤالين مختلفين يتصادموا، فيتمنع سؤال
    مشروع. البصمة الكاملة مابتصادمش إلا لو السؤال هو هو.
    """
    import hashlib
    return hashlib.sha256(_norm(question).encode("utf-8")).hexdigest()[:16]


def similar(a: str, b: str, threshold: float = 0.85) -> bool:
    """تكرار قريب: نفس السؤال بصياغة مختلفة قليلًا."""
    import difflib
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio() >= threshold


def classify(question: str) -> tuple[str, str]:
    """نوع الغموض ومفتاحه (بصمة السؤال الكامل)."""
    q = _norm(question)
    kind = "other"
    # أطول علامة مطابقة تفوز: «لمين» أدق من «مين»، و«أنهي ملف» أدق من «أنهي».
    best = 0
    for name, (_label, cues) in AMBIGUITY.items():
        for cue in cues:
            c = _norm(cue)
            if c and c in q and len(c) > best:
                best = len(c)
                kind = name
    return kind, question_key(question)


def label(kind: str) -> str:
    return AMBIGUITY.get(kind, ("غموض غير مصنّف", ()))[0]


class QuestionLedger:
    """دفتر الأسئلة: عدّ، وجواب بيتحوّل تفضيلًا، ورفض للسؤال التالت."""

    def __init__(self, db_path: str | Path) -> None:
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(questions)")}
        if "text" not in cols:      # ترحيل: الصفوف القديمة تفضل مقروءة
            self.db.execute(
                "ALTER TABLE questions ADD COLUMN text TEXT NOT NULL DEFAULT ''")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # -- السؤال ----------------------------------------------------
    def asks(self, kind: str, key: str) -> int:
        row = self.db.execute(
            "SELECT COUNT(*) FROM questions WHERE kind=? AND key=?",
            (kind, key)).fetchone()
        return int(row[0]) if row else 0

    def answer_for(self, kind: str, key: str) -> str:
        row = self.db.execute(
            "SELECT answer FROM questions WHERE kind=? AND key=? AND answer IS NOT NULL"
            " ORDER BY answer_at DESC LIMIT 1", (kind, key)).fetchone()
        return str(row[0]) if row and row[0] else ""

    def should_ask(self, kind: str, key: str, text: str = "") -> tuple[bool, str]:
        """(هل يُسأل؟، السبب). السبب 'answered' أو 'third' لما يكون ممنوعًا.

        التكرار الحرفي بالبصمة، والقريب بالتشابه — والاتنين مسجلين، فمفيش
        تصادم بيقفل سؤالًا مشروع.
        """
        if self.answer_for(kind, key):
            return False, "answered"
        if self.asks(kind, key) >= MAX_ASKS:
            return False, "third"
        if text:
            for row in self.db.execute(
                    "SELECT text, answer FROM questions WHERE kind=? AND text<>''",
                    (kind,)).fetchall():
                if similar(text, row["text"]):
                    if row["answer"]:
                        return False, "answered"
                    if self.asks(kind, key) >= MAX_ASKS:
                        return False, "third"
        return True, ""

    def record_ask(self, kind: str, key: str, text: str = "") -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO questions(kind, key, asked_at, text) VALUES (?,?,?,?)",
                (kind, key, time.time(), text))
            self.db.commit()

    def record_answer(self, kind: str, key: str, answer: str,
                      source: str = "user") -> None:
        """الجواب بيتحول تفضيلًا: صف السؤال بياخد الجواب، والمرة الجاية مفيش سؤال."""
        with self._lock:
            self.db.execute(
                "INSERT INTO questions(kind, key, asked_at, answer, answer_source,"
                " answer_at) VALUES (?,?,?,?,?,?)",
                (kind, key, time.time(), answer, source, time.time()))
            self.db.commit()

    # -- الافتراض ---------------------------------------------------
    def note_assumption(self, text: str, kind: str, reason: str,
                        assumed: str = "") -> None:
        """الافتراض المعلن. ``text`` هو السؤال المرفوض، و``assumed`` هو اللي
        مشي عليه فعلًا — الاثنان بيتسجلوا، لأن تسجيل السؤال لوحده مش افتراض."""
        with self._lock:
            self.db.execute(
                "INSERT INTO assumptions(kind, text, reason, created_at)"
                " VALUES (?,?,?,?)",
                (kind, (text + (" → افترضت: " + assumed if assumed else "")).strip(),
                 reason, time.time()))
            self.db.commit()

    def assumptions(self, limit: int = 20) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM assumptions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        total = self.db.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
        answered = self.db.execute(
            "SELECT COUNT(*) FROM questions WHERE answer IS NOT NULL").fetchone()[0]
        assumed = self.db.execute("SELECT COUNT(*) FROM assumptions").fetchone()[0]
        by_kind = {r["kind"]: r["n"] for r in self.db.execute(
            "SELECT kind, COUNT(*) AS n FROM questions GROUP BY kind")}
        return {"asks": int(total), "answered": int(answered),
                "assumptions": int(assumed), "by_kind": by_kind}
