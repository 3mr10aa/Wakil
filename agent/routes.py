"""سُلَّم الطرق: اختيار الطريق الذي يردّ، وحدوده، وسطر فشله.

الفكرة (docs/ROUTE-LADDER-AR.md): الطريق يُختار لكل نداء موديل، لا لكل جلسة.
الدرجات بالترتيب: R1 محلي، R2 مضيف على الشبكة المحلية، R3 مضيفنا على الإنترنت،
R4 مزود خارجي. فإن سقطت الأربعة فالأرضية: رد مكتوب يسمّي كل طريق وسببه، والطلب
يُسجَّل في الطابور.

قواعد ثابتة في هذا الملف:

- الصحة دليل بطابع زمني، لا قيمة منطقية. «مجهول» ليست «سليم» وليست «معطّل».
- درجة الخصوصية تُفرض هنا، ولا تُخمَّن هنا. المستدعي يقول درجة المحتوى؛ هذا
  الملف يمنع الطريق الذي لا يجوز له. لا مصنِّف محتوى في هذا الملف عن قصد:
  تخمين خاطئ في الاتجاه الآمن يعطّل التطبيق، وفي الاتجاه الآخر يسرّب.
- سطر الفشل عربي، والكود إنجليزي ثابت. لا نص خطأ خام يصل إلى الشاشة.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Literal

# ---------------------------------------------------------------- الرموز

Grade = Literal["private", "no_train", "public"]

R1, R2, R3, R4 = "r1", "r2", "r3", "r4"
RUNGS: tuple[str, ...] = (R1, R2, R3, R4)

#: المحتوى الخاص لا يغادر الجهاز: R1 فقط.
#: محتوى «بلا تدريب» يجوز لمضيفينا (R2/R3) ومزود لا يدرّب، لا لمزود يدرّب.
#: العام يجوز لأي طريق.
ALLOWED_BY_GRADE: dict[str, tuple[str, ...]] = {
    "private": (R1,),
    "no_train": (R1, R2, R3, R4),
    "public": (R1, R2, R3, R4),
}

#: المزودون الذين يدرّبون على المدخلات: لا يُرسل لهم إلا العام.
TRAINING_PROVIDERS = frozenset({"kilo", "gemini-free"})

#: حدود الزمن لأول توكن، بالثواني. أرقام بداية تصميم، تُظبط بالقياس على الجهاز.
TTFT_LIMIT: dict[str, float] = {R1: 20.0, R2: 5.0, R3: 8.0, R4: 15.0}

#: صحة حديثة تعني أننا لا نعيد الفحص قبل مرور هذه المدة.
HEALTH_TTL: dict[str, float] = {R1: 5.0, R2: 30.0, R3: 60.0, R4: 300.0}

#: أكواد الفشل، ولكل كود سطر عربي وإجراء تالٍ.
FAILURE_LINES: dict[str, tuple[str, str]] = {
    "r1_no_model": ("مفيش موديل محلي متاح", "next"),
    "r1_oom": ("الذاكرة مش كافية للموديل المحلي", "next"),
    "r2_unreachable": ("جهازك مش بيرد على الشبكة", "next"),
    "r2_cert_mismatch": ("شهادة الجهاز اتغيّرت — اتأكد إنه جهازك", "stop"),
    "r3_offline": ("مفيش إنترنت دلوقتي", "floor"),
    "r3_host_down": ("سيرفرنا مش بيرد", "next"),
    "r4_no_key": ("مفيش مفتاح للمزود", "floor"),
    "r4_cooldown": ("المزود رفض آخر محاولات — بنستنى", "next"),
    "r4_training_forbidden": (
        "المزود ده بيدرّب على المحتوى، والمحتوى ده خاص",
        "next",
    ),
    "r4_bad_request": ("الطلب نفسه مرفوض من المزود", "stop"),
    "privacy_blocked": ("المحتوى خاص — مايخرجش من الجهاز", "stop"),
    "timeout": ("الطريق اتأخر عن حده", "next"),
    "all_routes_failed": ("مقدرتش أوصل لأي طريق", "floor"),
}

#: الإجراءات: next = انزل درجة، stop = قف ولا تنزل، floor = الأرضية والطابور.
NEXT, STOP, FLOOR = "next", "stop", "floor"


def failure_line(code: str) -> str:
    """السطر العربي لكود فشل. الكود المجهول يبقى كودًا لا سطرًا ملفَّقًا."""
    return FAILURE_LINES.get(code, (f"فشل غير معروف: {code}", FLOOR))[0]


def failure_action(code: str) -> str:
    return FAILURE_LINES.get(code, (code, FLOOR))[1]


# ---------------------------------------------------------------- الصحة


@dataclass
class Health:
    """دليل على حالة طريق، له طابع زمني. بلا طابع زمني = مجهول."""

    ok: bool
    code: str = ""
    at: float = 0.0

    @property
    def known(self) -> bool:
        return self.at > 0.0


class HealthCache:
    """كاش صحة الطرق. لا يفحص شيئًا بنفسه: يسجّل ما رصده المنادي."""

    def __init__(self, clock=None) -> None:
        self._items: dict[str, Health] = {}
        self._clock = clock or (lambda: __import__("time").monotonic())

    def record(self, rung: str, ok: bool, code: str = "") -> Health:
        h = Health(ok=ok, code="" if ok else code, at=self._clock())
        self._items[rung] = h
        return h

    def get(self, rung: str) -> Health:
        return self._items.get(rung, Health(ok=False, code="", at=0.0))

    def fresh(self, rung: str) -> bool:
        h = self.get(rung)
        if not h.known:
            return False
        return (self._clock() - h.at) < HEALTH_TTL.get(rung, 60.0)

    def usable(self, rung: str) -> bool | None:
        """True/False لدليل حديث، None لدليل قديم أو غائب."""
        return self.get(rung).ok if self.fresh(rung) else None


# ---------------------------------------------------------------- الاختيار


@dataclass
class Availability:
    """ما هو متاح الآن، كما رصده المنادي. هذا الملف لا يفحص الشبكة."""

    local_model: bool = False
    lan_host: bool = False
    online: bool = False
    our_host: bool = False
    provider_key: bool = False
    provider: str = ""
    lan_paired: bool = True

    def has(self, rung: str) -> bool:
        return {
            R1: self.local_model,
            R2: self.lan_host and self.lan_paired,
            # R3 يحتاج شيئين مختلفين: شبكة، ومضيفنا بيرد. الفرق بينهما هو
            # الفرق بين r3_offline و r3_host_down، وهو اللي يحدد الطريق بعده.
            R3: self.online and self.our_host,
            R4: self.online and self.provider_key,
        }[rung]


@dataclass
class Decision:
    """الطريق المختار، أو الأرضية، مع سبب مقروء وكود."""

    rung: str = ""
    grade: str = "private"
    fell_back_from: list[str] = field(default_factory=list)
    blocked: list[tuple[str, str]] = field(default_factory=list)
    floor: bool = False
    code: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.rung) and not self.floor

    def as_result(self, target: str = "", model: str = "") -> dict:
        """الشكل الذي يذهب إلى الواجهة والسجل مع كل رد."""
        return {
            "rung": self.rung or "floor",
            "target": target,
            "model": model,
            "fell_back_from": list(self.fell_back_from),
            "reason_code": self.code,
            "floor": self.floor,
        }

    def line(self) -> str:
        if self.floor:
            reasons = "، ".join(failure_line(c) for _, c in self.blocked) or "مفيش طريق"
            return f"{failure_line('all_routes_failed')}: {reasons}"
        return ""


def _grade_allows(grade: str, rung: str) -> bool:
    return rung in ALLOWED_BY_GRADE.get(grade, ALLOWED_BY_GRADE["private"])


def _provider_trains(provider: str) -> bool:
    return provider.strip().lower() in TRAINING_PROVIDERS


def select(
    availability: Availability,
    health: HealthCache,
    grade: str = "private",
    *,
    skip: Iterable[str] = (),
    force: str | None = None,
) -> Decision:
    """يختار أول درجة تسمح بها الخصوصية، ومتاحة، وليست معطّلة.

    ``force`` يسمح بطلب درجة بعينها (اختيار المستخدم)، ويمرّ بنفس الفحوص:
    الخصوصية والمتاح. طلب درجة غير جائزة يُرفض ولا يُنفَّذ.
    """
    skipped = set(skip)
    dec = Decision(grade=grade)

    order = (force,) if force else RUNGS
    if force and force not in RUNGS:
        dec.floor = True
        dec.code = "unknown_rung"
        return dec

    for rung in order:
        if rung in skipped:
            dec.blocked.append((rung, "skipped"))
            continue
        if not _grade_allows(grade, rung):
            dec.blocked.append((rung, "privacy_blocked"))
            continue
        if rung == R4 and _provider_trains(availability.provider) and grade != "public":
            dec.blocked.append((rung, "r4_training_forbidden"))
            continue
        if not availability.has(rung):
            dec.blocked.append((rung, _unavailable_code(rung, availability)))
            continue
        state = health.usable(rung)
        if state is False:
            dec.blocked.append((rung, health.get(rung).code or _unavailable_code(rung, availability)))
            continue
        dec.rung = rung
        dec.code = "forced" if force else ""
        dec.fell_back_from = [r for r, _ in dec.blocked]
        return dec

    dec.floor = True
    dec.code = "all_routes_failed"
    dec.fell_back_from = [r for r, _ in dec.blocked]
    return dec


def _unavailable_code(rung: str, a: Availability) -> str:
    if rung == R1:
        return "r1_no_model"
    if rung == R2:
        return "r2_unreachable"
    if rung == R3:
        return "r3_offline" if not a.online else "r3_host_down"
    return "r4_no_key" if not a.provider_key else "r4_cooldown"


def classify_failure(rung: str, exc: BaseException | None = None, status: int | None = None) -> str:
    """يحوّل فشلًا إلى كود ثابت، ويفرّق عطل الطريق من عطل الطلب.

    413/415 ليست أعطال طريق: إعادة إرسالها لطريق آخر تكرّر الغلط نفسه.
    """
    if status in (413, 415, 400, 422):
        return "r4_bad_request"
    if status == 429:
        return "r4_cooldown"
    if rung == R1:
        return "r1_no_model"
    if rung == R2:
        return "r2_unreachable"
    if rung == R3:
        return "r3_host_down"
    if isinstance(exc, TimeoutError):
        return "timeout"
    return "r4_cooldown"


def next_after(code: str, dec: Decision) -> str:
    """ماذا بعد كود فشل: درجة تالية، أو توقف، أو الأرضية."""
    action = failure_action(code)
    if action == NEXT:
        nxt = _rung_after(dec.rung)
        return nxt or "floor"
    if action == STOP:
        return "stop"
    return "floor"


def _rung_after(rung: str) -> str:
    try:
        i = RUNGS.index(rung)
    except ValueError:
        return ""
    return RUNGS[i + 1] if i + 1 < len(RUNGS) else ""


def describe(dec: Decision) -> dict:
    """ملخص للوحة الحالة: من ردّ، ومن سقط، ولماذا."""
    return {
        "rung": dec.rung or "floor",
        "floor": dec.floor,
        "grade": dec.grade,
        "fell_back_from": list(dec.fell_back_from),
        "blocked": [{"rung": r, "code": c, "line": failure_line(c)} for r, c in dec.blocked],
        "line": dec.line(),
    }


# ---------------------------------------------------------------- السُّلَّم


def _host_of(url: str) -> str:
    from urllib.parse import urlparse

    try:
        return (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return ""


def is_local_host(host: str) -> bool:
    """هل العنوان على نفس الجهاز أو في شبكة خاصة؟ سياسة واحدة يستخدمها الجميع."""
    h = (host or "").lower()
    if _is_loopback(h) or _is_private(h):
        return True
    return False


def _is_loopback(host: str) -> bool:
    return host in ("localhost", "127.0.0.1", "::1") or host.startswith("127.")


def _is_private(host: str) -> bool:
    import ipaddress

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private and not ip.is_loopback


class Ladder:
    """يصنّف مزودي الإعدادات إلى درجات، ويختار، ويتذكّر ما رصده.

    التصنيف من العنوان، لا من الاسم: عنوان محلي = R1، عنوان في شبكة خاصة =
    R2، عنوان مذكور في ``our_hosts`` = R3، وأي عنوان آخر = R4. هذا يعني أن
    ملف الإعدادات هو مصدر الحقيقة، ولا يوجد جدول يُصان باليد.
    """

    def __init__(self, cfg, health: HealthCache | None = None, clock=None) -> None:
        self.cfg = cfg
        self.health = health or HealthCache(clock=clock)
        self.offline = False
        self.last_rung = ""

    # -- التصنيف ---------------------------------------------------
    def our_hosts(self) -> set[str]:
        raw = getattr(self.cfg, "our_hosts", None) or []
        return {str(x).strip().lower() for x in raw if str(x).strip()}

    def rung_of(self, provider) -> str:
        # المحرك المدمج مش نداء شبكة أصلًا: بيشتغل في نفس العملية على موديل
        # على القرص. تصنيفه من `base_url` الفاضي كان بيحطه في R4 (بعيد)،
        # فالسُّلَّم ما كانش بيختاره — والرد كان بيرجع «مش قادر أوصل للمحرك».
        if str(getattr(provider, "kind", "") or "").lower() == "embedded":
            return R1
        host = _host_of(getattr(provider, "base_url", ""))
        if _is_loopback(host):
            return R1
        if _is_private(host):
            return R2
        if host and host in self.our_hosts():
            return R3
        return R4

    def by_rung(self) -> dict[str, list]:
        out: dict[str, list] = {r: [] for r in RUNGS}
        for p in getattr(self.cfg, "providers", []) or []:
            out[self.rung_of(p)].append(p)
        return out

    def provider_names(self, rung: str, grade: str = "no_train") -> set[str]:
        """أسماء المزودين الجائزين في درجة. لمزود يدرّب: العام فقط."""
        names = set()
        for p in self.by_rung().get(rung, []):
            if grade != "public" and _provider_trains(getattr(p, "name", "")):
                continue
            names.add(p.name)
        return names

    def _has_key(self, provider) -> bool:
        import os

        env = getattr(provider, "api_key_env", "") or ""
        if not env:
            return True  # مزود بلا مفتاح (محلي أو مجهول) لا يحتاج واحدًا
        return bool(os.environ.get(env))

    # -- الحالة ----------------------------------------------------
    def availability(self, grade: str = "no_train") -> Availability:
        rows = self.by_rung()
        r4_allowed = self.provider_names(R4, grade)
        return Availability(
            local_model=bool(rows.get(R1)),
            lan_host=bool(rows.get(R2)),
            lan_paired=True,
            online=not self.offline,
            our_host=bool(rows.get(R3)),
            provider_key=any(self._has_key(p) for p in rows.get(R4, [])
                             if p.name in r4_allowed),
        )

    def record(self, rung: str, ok: bool, code: str = "") -> None:
        self.health.record(rung, ok, code)
        if ok:
            self.offline = False
            self.last_rung = rung
        elif code in ("r3_offline", "r4_offline", "offline"):
            self.offline = True

    # -- الاختيار ---------------------------------------------------
    def choose(self, grade: str = "no_train", skip=(), force: str | None = None) -> Decision:
        dec = select(self.availability(grade), self.health, grade, skip=skip, force=force)
        # السبب الحقيقي لسقوط R4 لما يكون الوحيد المتاح ويدرّب: نقوله صراحة.
        rows = self.by_rung().get(R4, [])
        if (not dec.ok and rows and grade != "public"
                and all(_provider_trains(p.name) for p in rows)
                and any(self._has_key(p) for p in rows)
                and not any(c == "r4_training_forbidden" for _, c in dec.blocked)):
            dec.blocked.append((R4, "r4_training_forbidden"))
        return dec
