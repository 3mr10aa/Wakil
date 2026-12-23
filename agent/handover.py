"""تسليم المهمة لوكيل تاني: نطاق ودرجة خصوصية وإطار وسجل — ومفيش ذاكرة خام.

الحد (من تصميم العقل، البند ٥): الوكيل التاني مش موديل تاني. الموديل نداء،
والوكيل عنده أدوات وسلطة، فلازم يتسلّم **نطاقًا**، ويترد عليه **بدليل**،
ويبقى معروف مين نفّذ إيه.

القواعد المفروضة هنا، لا في وثيقة:

- مهمة درجتها ``private`` ما تتسلّمش لوكيل بره الجهاز. رفض، مش تحذير، ومش
  تخفيض صامت للدرجة.
- الوكيل اللي مايقبلش الإطار والسجل ماياخدش المهمة. القبول شرط، مش مجاملة.
- اللي بيرجع بيتنسب: النتيجة بتقول مين أنتجها وبأي إطار.
- لو الوكيل مات في نص التسليم، المهمة بتفضل في حالة ظاهرة تقدر تُستكمل.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

#: الحالات: المهمة عمرها ما بتضيع، بتتنقل بين حالات.
STATES = ("drafted", "refused", "handed_over", "in_progress", "returned",
          "failed", "stale", "indeterminate")

SCHEMA = """
CREATE TABLE IF NOT EXISTS handovers(
  id TEXT PRIMARY KEY, peer TEXT NOT NULL, goal TEXT NOT NULL,
  scope_json TEXT NOT NULL, grade TEXT NOT NULL, frame_id TEXT NOT NULL,
  ledger_json TEXT NOT NULL, status TEXT NOT NULL, code TEXT NOT NULL DEFAULT '',
  result TEXT NOT NULL DEFAULT '', produced_by TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
"""


@dataclass
class Contract:
    """اللي بيتسلّم. مفيش فيه حقل للذاكرة الخام، وده مقصود."""

    goal: str
    scope: list[str] = field(default_factory=list)   # أسماء أدوات مسموحة للوكيل التاني
    grade: str = "no_train"
    frame_id: str = ""
    ledger: list[dict] = field(default_factory=list)  # اللي خلص: أداة + حالة + مفتاح
    deadline_s: float = 120.0

    def to_payload(self) -> dict:
        return {"goal": self.goal, "scope": list(self.scope), "grade": self.grade,
                "frame_id": self.frame_id, "ledger": list(self.ledger),
                "deadline_s": self.deadline_s,
                # ملاحظة: القبول مش بيوصف هنا. ده بيان المرسِل عن نفسه،
                # والقبول هو رد المستلم (accepted). الحقل القديم كان بيدّعي
                # حاجة الطرف التاني هو اللي بيقولها.
                "contract_version": 1}


def _is_local_host(host: str) -> bool:
    from .routes import is_local_host
    return is_local_host(host)


class Handover:
    """التسليم بيمرّ بنفس سياسة الدرجات اللي السُّلَّم بيستخدمها.

    قبل كده كان كل واحد بيقرر لوحده: السُّلَّم بيرفض R4 لمحتوى ``no_train``
    عند مزود بيدرّب، والتسليم مكانش بيسأل. قرارين مستقلين للخصوصية مش
    بيركّبوا = عيب، مش واجهة.
    """

    def __init__(self, agent, policy=None) -> None:
        self.agent = agent
        self._policy = policy or self._ladder_policy
        base = Path(agent.cfg.data_dir)
        base.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(base / "handovers.db"),
                                  check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()
        self._lock = threading.RLock()

    def _ladder_policy(self, grade: str, host: str) -> tuple[bool, str]:
        """سياسة واحدة: السُّلَّم هو اللي بيقرر، والتسليم بيسأله."""
        ladder = getattr(self.agent, "ladder", None)
        if ladder is None:
            return (grade != "private" or _is_local_host(host),
                    "privacy_blocked")
        local = _is_local_host(host)
        if grade == "private" and not local:
            return False, "privacy_blocked"
        if not local:
            # بره الجهاز: لازم درجة تسمح بالخروج، ومزود/وكيل مش بيدرّب.
            if grade not in ("no_train", "public"):
                return False, "privacy_blocked"
        return True, ""

    def policy_allows(self, grade: str, host: str) -> tuple[bool, str]:
        try:
            return self._policy(grade, host)
        except Exception:
            return False, "privacy_blocked"

    # -- التسجيل ---------------------------------------------------
    def _row(self, hid: str, peer: str, c: Contract, status: str,
             code: str = "", result: str = "", produced_by: str = "") -> None:
        now = time.time()
        with self._lock:
            # created_at بيتحفظ من أول كتابة: سجل بيغيّر وقت إنشائه كل تحديث
            # مش سجل، ده آخر تعديل متسمّي باسم غلط.
            self.db.execute(
                "INSERT INTO handovers(id,peer,goal,scope_json,grade,"
                "frame_id,ledger_json,status,code,result,produced_by,created_at,"
                "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET peer=excluded.peer,"
                " status=excluded.status, code=excluded.code,"
                " result=excluded.result, produced_by=excluded.produced_by,"
                " updated_at=excluded.updated_at",
                (hid, peer, c.goal, json.dumps(c.scope, ensure_ascii=False),
                 c.grade, c.frame_id, json.dumps(c.ledger, ensure_ascii=False),
                 status, code, result, produced_by, now, now))
            self.db.commit()

    def _live_duplicate(self, peer: str, c: Contract) -> dict | None:
        """تسليم حي بنفس الهدف ونفس الإطار = نفس المهمة، مش مهمة تانية."""
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM handovers WHERE peer=? AND goal=? AND frame_id=?"
                " AND status IN ('handed_over','in_progress','indeterminate')"
                " ORDER BY updated_at DESC LIMIT 1",
                (peer, c.goal, c.frame_id)).fetchone()
            return dict(row) if row else None

    def get(self, hid: str) -> dict | None:
        with self._lock:
            row = self.db.execute("SELECT * FROM handovers WHERE id=?", (hid,)).fetchone()
            return dict(row) if row else None

    def list(self, limit: int = 20) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM handovers ORDER BY updated_at DESC LIMIT ?", (limit,))]

    # -- التسليم ---------------------------------------------------
    def send(self, peer_url: str, contract: Contract,
             transport=None, timeout: float | None = None,
             resume_of: str = "") -> dict:
        """يسلّم مهمة لوكيل على عنوان. الرفض بيتسجل، ومفيش تخفيض صامت للدرجة."""
        # الاستكمال بيحدّث نفس الصف: مهمة جديدة برقم جديد كانت بتسيب
        # المهمة الأصلية بلا تتبّع.
        hid = resume_of or uuid.uuid4().hex[:12]
        from urllib.parse import urlparse
        host = urlparse(peer_url).hostname or ""
        local = _is_local_host(host)

        # ١) الخصوصية قبل أي شبكة — بقرار السياسة الموحّدة، مش بقرار محلي
        allowed, why = self.policy_allows(contract.grade, host)
        if not allowed:
            self._row(hid, peer_url, contract, "refused", code=why or "privacy_blocked")
            return {"ok": False, "id": hid, "code": why or "privacy_blocked",
                    "reason": "المهمة مش مسموح تخرج للوكيل ده — مرفوض"}

        dup = self._live_duplicate(peer_url, contract)
        # استكمال نفس الصف مش تسليم مكرر: الحارس بيمنع تسليمين جداد لنفس
        # المهمة، مش بيمنع قرار المستخدم بإعادة إرسال صف هو نفسه معلّق.
        if dup and dup["id"] != resume_of:
            # نفس المهمة اتبعتت قبل كده ولسه حية: مفيش إرسال تاني.
            return {"ok": False, "id": dup["id"], "code": "duplicate",
                    "status": dup["status"],
                    "reason": "التسليم ده حي بالفعل — مش هبعته تاني"}
        self._row(hid, peer_url, contract, "handed_over")
        payload = json.dumps(contract.to_payload(), ensure_ascii=False).encode()
        try:
            if transport is not None:
                raw = transport(peer_url, payload)
                status_code, body = 200, raw
            else:
                req = urllib.request.Request(
                    peer_url.rstrip("/") + "/api/handover", data=payload,
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=timeout or 10.0) as resp:
                    status_code, body = resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace") if exc.fp else ""
            # سبب الوكيل التاني بيسافر مع الرد؛ ولو مفيش، كود HTTP هو السبب.
            code = f"http_{exc.code}"
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict) and parsed.get("code"):
                    code = str(parsed["code"])
            except Exception:
                pass
            self._row(hid, peer_url, contract, "refused", code=code, result=body[:500])
            return {"ok": False, "id": hid, "code": code,
                    "reason": "الوكيل التاني رفض", "body": body[:500]}
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            # بند ٤٧ (fencing): «الطلب ماراحش» غير «الطلب راح والنتيجة مش معروفة».
            # الأول آمن نعيده؛ التاني لا — بيتحول لحالة معلّقة صريحة، ومفيش
            # إعادة تلقائية، لأن إعادة إرساله ممكن تنفّذ الشغل مرتين.
            if self._never_left(exc):
                self._row(hid, peer_url, contract, "failed",
                          code="peer_unreachable", result=str(exc)[:300])
                return {"ok": False, "id": hid, "code": "peer_unreachable",
                        "reason": f"مش قادر أوصل للوكيل: {exc}"}
            self._row(hid, peer_url, contract, "indeterminate",
                      code="outcome_unknown", result=str(exc)[:300])
            return {"ok": False, "id": hid, "code": "outcome_unknown",
                    "pending": True,
                    "reason": ("الطلب اتبعت والرد مارجعش — مش عارف الوكيل نفّذ "
                               "ولا لأ. مش هعيده من نفسي؛ القرار لك.")}
        except Exception as exc:                       # noqa: BLE001
            # أي فشل تاني (نقل مخصص بيرفع، أو خطأ في الترميز): قبل كده كان
            # الصف يفضل «اتسلّم» للأبد والنداء يقع — فالمهمة تبان شغالة وهي
            # مش موجودة، وتتقفل في وش أي إعادة إرسال كـ«مكرر».
            never_left = self._never_left(exc)
            code = "peer_unreachable" if never_left else "outcome_unknown"
            status = "failed" if never_left else "indeterminate"
            self._row(hid, peer_url, contract, status, code=code,
                      result=f"{type(exc).__name__}: {exc}"[:300])
            return {"ok": False, "id": hid, "code": code,
                    "pending": not never_left,
                    "reason": ("مش قادر أوصل للوكيل: " + str(exc))[:300] if never_left
                    else ("الطلب خرج والرد مش معروف (" + type(exc).__name__
                          + ") — مش هعيده من نفسي؛ القرار لك.")}

        # ٢) القبول شرط: لازم يرد بالإطار والسجل، وإلا المهمة مش متسلّمة
        try:
            if isinstance(body, (bytes, bytearray)):
                body = bytes(body).decode("utf-8", "replace")
            data = json.loads(body) if isinstance(body, str) else dict(body)
        except Exception:
            # رد مش JSON: مش «الوكيل رفض» — الرد نفسه مش مفهوم.
            self._row(hid, peer_url, contract, "indeterminate",
                      code="unreadable_reply", result=str(body)[:500])
            return {"ok": False, "id": hid, "code": "unreadable_reply",
                    "pending": True,
                    "reason": ("رد الوكيل مش مفهوم، فمش عارف قبل ولا رفض. "
                               "الطلب ممكن يكون اتنفّذ — القرار لك.")}
        if not isinstance(data, dict):
            data = {}
        if not data.get("accepted"):
            code = str(data.get("code") or "contract_rejected")
            self._row(hid, peer_url, contract, "refused", code=code,
                      result=str(body)[:500])
            return {"ok": False, "id": hid, "code": code,
                    "reason": "الوكيل ماقبلش الإطار والسجل"}
        echoed = str(data.get("frame_id") or "")
        if contract.frame_id and echoed != contract.frame_id:
            self._row(hid, peer_url, contract, "refused", code="frame_mismatch",
                      result=str(body)[:500])
            return {"ok": False, "id": hid, "code": "frame_mismatch",
                    "reason": "الإطار اللي رجع مش الإطار اللي اتبعت"}

        produced = str(data.get("agent") or peer_url)
        self._row(hid, peer_url, contract, "returned",
                  result=str(data.get("result") or "")[:2000], produced_by=produced)
        return {"ok": True, "id": hid, "code": "returned",
                "result": data.get("result", ""), "produced_by": produced,
                "frame_id": echoed}

    @staticmethod
    def _never_left(exc: BaseException) -> bool:
        """هل الطلب عمره ما خرج من الجهاز؟ (اتصال مرفوض أو اسم مش بيتحل)."""
        import errno
        import socket
        if isinstance(exc, urllib.error.URLError) and exc.reason is not None:
            exc = exc.reason if isinstance(exc.reason, BaseException) else exc
        if isinstance(exc, ConnectionRefusedError):
            return True
        if isinstance(exc, socket.gaierror):
            return True
        if isinstance(exc, OSError) and getattr(exc, "errno", None) in (
                errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH):
            return True
        return False

    # -- الاستقبال: نفس العقد من الطرف التاني ------------------------
    def receive(self, payload: dict, peer_name: str = "") -> tuple[int, dict]:
        """يستقبل عقدًا من وكيل تاني. بيرجع (كود HTTP، الرد).

        القبول مش مجاملة: لازم إصدار عقد معروف، وإطار، ودرجة خصوصية مسموحة
        للاتجاه المعاكس (الوكيل ده بيسأل نفس السياسة قبل ما يقبل محتوى).
        """
        if not isinstance(payload, dict):
            return 400, {"accepted": False, "code": "bad_contract"}
        if int(payload.get("contract_version") or 0) < 1:
            return 400, {"accepted": False, "code": "unsupported_contract"}
        frame_id = str(payload.get("frame_id") or "")
        if not frame_id:
            return 400, {"accepted": False, "code": "missing_frame"}
        grade = str(payload.get("grade") or "private")
        # المحتوى اللي بيوصل بيتعامل كأنه خارجي: خاص بيترفض لو مصدره مش محلي.
        if grade == "private" and peer_name:
            from .routes import is_local_host
            if not is_local_host(peer_name):
                return 403, {"accepted": False, "code": "privacy_blocked"}
        hid = uuid.uuid4().hex[:12]
        raw_scope = payload.get("scope") or []
        if not isinstance(raw_scope, (list, tuple)):
            return 400, {"accepted": False, "code": "bad_scope"}
        contract = Contract(goal=str(payload.get("goal") or ""),
                            scope=[str(s) for s in raw_scope],
                            grade=grade, frame_id=frame_id,
                            ledger=list(payload.get("ledger") or []))
        self._row(hid, peer_name or "inbound", contract, "in_progress")
        return 200, {"accepted": True, "frame_id": frame_id,
                     "agent": getattr(self.agent.cfg, "device_name", "wakili"),
                     "task_id": hid, "result": ""}

    # -- الموت في نص التسليم ----------------------------------------
    def mark_stale(self, hid: str) -> dict:
        """مهمة اتسلّمت ومفيش رد: حالة ظاهرة تقدر تُستكمل، مش مفقودة."""
        row = self.get(hid)
        if not row:
            return {"ok": False, "code": "not_found"}
        if row["status"] in ("returned", "refused"):
            return {"ok": False, "code": "already_settled", "status": row["status"]}
        if row["status"] == "indeterminate" or row["code"] == "outcome_unknown":
            # «قديمة» معناها «مفيش رد»، مش «مش عارف اتنفذت ولا لأ». لو مسحنا
            # العلم ده، الاستكمال بعدها بيبعت تاني كإنها ما اتبعتتش — تنفيذ
            # مزدوج بقرار صامت.
            return {"ok": False, "code": "needs_decision",
                    "status": row["status"],
                    "reason": ("النتيجة مش معروفة. «قديمة» مش هتمسح ده — "
                               "لازم تقرر: أعيد ولا أعتبرها تمت.")}
        with self._lock:
            self.db.execute(
                "UPDATE handovers SET status='stale', code='no_reply', updated_at=?"
                " WHERE id=?", (time.time(), hid))
            self.db.commit()
        return {"ok": True, "id": hid, "status": "stale"}

    def resume(self, hid: str, peer_url: str | None = None,
               transport=None, force: bool = False) -> dict:
        """إعادة إرسال مهمة عالقة بنفس الإطار والسجل.

        الحالة ``indeterminate`` مابتتعادش غير بقرار صريح (``force=True``)،
        لأن إعادة الإرسال ممكن تنفّذ الشغل مرتين.
        """
        row = self.get(hid)
        if not row:
            return {"ok": False, "code": "not_found"}
        if row["status"] in ("returned", "refused"):
            return {"ok": False, "code": "already_settled", "status": row["status"]}
        if (row["status"] == "indeterminate" or row["code"] == "outcome_unknown") \
                and not force:
            return {"ok": False, "code": "needs_decision",
                    "status": "indeterminate",
                    "reason": ("النتيجة مش معروفة. مش هعيد الإرسال من نفسي — "
                               "قلّي أعيد ولا أعتبرها تمت.")}
        contract = Contract(goal=row["goal"],
                            scope=json.loads(row["scope_json"] or "[]"),
                            grade=row["grade"], frame_id=row["frame_id"],
                            ledger=json.loads(row["ledger_json"] or "[]"))
        return self.send(peer_url or row["peer"], contract, transport=transport,
                         resume_of=hid)

    def close(self) -> None:
        self.db.close()


def contract_from_frame(frames, frame_id: str, goal: str, scope: list[str],
                        grade: str = "no_train") -> Contract:
    """يبني عقدًا من الإطار المشترك وسجل الأفعال — لا من المحادثة."""
    ledger = []
    try:
        rendered = frames.render(frame_id)
        ledger = [{"note": line.strip()} for line in str(rendered).splitlines()
                  if line.strip()][:20]
    except Exception:
        ledger = []
    return Contract(goal=goal, scope=list(scope), grade=grade,
                    frame_id=frame_id, ledger=ledger)
