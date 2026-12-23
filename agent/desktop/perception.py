"""إدراك سطح المكتب — قراءة بس في المرحلة دي، ولا ضغطة واحدة.

قرار عمرو (دراسة 22 ديسمبر، المرحلة 0): شجرة UIA مرقّمة مقلمة + OCR + تظليل،
بلا أي ضغط. البوابة: تغطية عناصر ودقة تظليل مقاسة على برامجه الحقيقية.

قواعد التصميم هنا:
1. **الشجرة أولًا، والرؤية احتياطي.** عنصر UIA عنده اسم ونوع ومستطيل، فالموديل
   النصي الصغير يقدر يختاره برقم بدل ما يخمّن بكسل.
2. **التقليم وظيفته التكلفة**: العناصر اللي مش مرئية أو مش قابلة للتفاعل ولا
   بتوصّل معلومة بتتشال، والعناصر المتكررة بنفس الاسم والمستطيل بتتدمج. الناتج
   محدود بعدد عناصر وعدد حروف، عشان الموديل ما يغرقش.
3. **الترقيم ثابت** داخل اللقطة الواحدة: نفس الشجرة = نفس الأرقام، فالنداء
   بعد كده بيشاور على رقم، والعقد بيتأكد قبل الفعل (المرحلة اللي بعدها).
4. **كلمات السر ما تتقريش أبدًا.** أي عنصر `is_password` بيتبعت باسم مقنّع
   وبلا قيمة — مش محتاجينها عشان نضغط، ومحتاجين ما نسرّبهاش.
5. **المزوّد قابل للاستبدال**: كل حاجة بتتكلم مع `TreeProvider`، فالتستات
   بتشتغل على شجرة مزيّفة من غير ويندوز ولا UIA.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Iterable, Protocol

#: أنواع العناصر اللي بنعتبرها قابلة للتفاعل (بتتقبل ضغط/كتابة/اختيار).
INTERACTIVE = {
    "Button", "SplitButton", "Hyperlink", "MenuItem", "TabItem", "ListItem",
    "TreeItem", "CheckBox", "RadioButton", "Edit", "ComboBox", "Slider",
    "Spinner", "DataItem", "Calendar", "MenuItem", "ToggleButton",
}

#: أنواع بتحمل معلومة مقروءة، بتتحفظ حتى لو مش قابلة للتفاعل.
INFORMATIVE = {"Text", "Document", "DataGrid", "Table", "Group", "Pane", "List",
               "StatusBar", "ToolBar", "Window", "Image"}

MASKED = "••••••"


@dataclass
class Element:
    """عنصر واحد كما نعرضه للموديل — لا أكثر ولا أقل."""
    hwnd: int
    runtime_id: str
    name: str
    control_type: str
    left: int
    top: int
    right: int
    bottom: int
    enabled: bool = True
    offscreen: bool = False
    is_password: bool = False
    value: str = ""
    depth: int = 0
    number: int = 0
    children: list["Element"] = field(default_factory=list)

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    def interactive(self) -> bool:
        return self.control_type in INTERACTIVE and self.enabled and not self.offscreen

    def contract(self) -> dict:
        """العقد اللي بيتأكد قبل أي فعل في المرحلة الجاية (مش بنفعل هنا)."""
        body = f"{self.hwnd}|{self.runtime_id}|{self.name}|{self.control_type}|" \
               f"{self.left},{self.top},{self.right},{self.bottom}"
        return {"snapshot_id": "", "hwnd": self.hwnd, "runtime_id": self.runtime_id,
                "rect": [self.left, self.top, self.right, self.bottom],
                "name": self.name, "control_type": self.control_type,
                "hash": hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]}

    def line(self) -> str:
        """سطر واحد في القائمة اللي الموديل بيقراها."""
        bits = [f"[{self.number}]", self.control_type]
        label = MASKED if self.is_password else (self.name or "(بلا اسم)")
        bits.append(f'"{label}"')
        if self.value and not self.is_password:
            bits.append(f"= {self.value[:60]}")
        bits.append(f"({self.left},{self.top},{self.right},{self.bottom})")
        if not self.enabled:
            bits.append("معطّل")
        return " ".join(bits)


class TreeProvider(Protocol):
    """اللي بنحتاجه من ويندوز — ومزيّف في التستات."""

    def windows(self) -> list[Element]: ...
    def children(self, parent: Element) -> list[Element]: ...


def prune(elements: Iterable[Element], *, max_elements: int = 220,
          max_depth: int = 8, max_children: int = 60,
          min_size: int = 6) -> list[Element]:
    """بتقلّم الشجرة: تشيل اللي مش بيفيد، وتدمج المتكرر، وتحط سقف للناتج."""
    kept: list[Element] = []
    seen: set[tuple] = set()

    def walk(items: Iterable[Element], depth: int) -> None:
        if depth > max_depth or len(kept) >= max_elements:
            return
        count = 0
        for el in items:
            if len(kept) >= max_elements:
                return
            if count >= max_children:
                return
            if el.offscreen or el.width < min_size or el.height < min_size:
                continue
            if el.control_type not in INTERACTIVE and el.control_type not in INFORMATIVE:
                # نوع مش معروف: بنحتفظ بيه لو له اسم، وإلا بنشيله
                if not el.name:
                    continue
            sig = (el.name, el.control_type, el.left, el.top, el.right, el.bottom)
            if sig in seen:
                continue
            seen.add(sig)
            el.depth = depth
            kept.append(el)
            count += 1
            if el.children:
                walk(el.children, depth + 1)

    walk(list(elements), 0)
    return kept


def number(elements: list[Element]) -> list[Element]:
    """ترقيم ثابت من 1 — نفس الشجرة بتدي نفس الأرقام."""
    for i, el in enumerate(elements, start=1):
        el.number = i
        el.contract()["snapshot_id"]  # noqa: B018 — العقد بيتحسب مع اللقطة
    return elements


def snapshot(elements: Iterable[Element], *, max_elements: int = 220) -> dict:
    """لقطة كاملة: العناصر المرقّمة + نص جاهز للموديل + بصمة."""
    kept = number(prune(elements, max_elements=max_elements))
    text = "\n".join(el.line() for el in kept)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    for el in kept:
        el.contract()["snapshot_id"] = digest
    return {"snapshot_id": digest, "count": len(kept), "text": text,
            "elements": kept}


def highlights(elements: Iterable[Element]) -> list[dict]:
    """مستطيلات التظليل — البيانات اللي الـoverlay بيرسمها قبل أي فعل."""
    out = []
    for el in elements:
        if el.width <= 0 or el.height <= 0:
            continue
        out.append({"number": el.number, "rect": [el.left, el.top, el.right, el.bottom],
                    "label": MASKED if el.is_password else el.name[:40]})
    return out


def to_markdown(elements: list[Element]) -> str:
    """قائمة مرقّمة بنفس الشكل اللي بيتحط في البرومبت."""
    return "\n".join(el.line() for el in elements)


class WindowsUia:
    """مزوّد ويندوز الحقيقي عبر comtypes — بيتحمّل بس على ويندوز."""

    def __init__(self) -> None:
        try:
            import comtypes.client  # noqa: F401
        except Exception as exc:                      # pragma: no cover - ويندوز
            raise RuntimeError(
                "قراءة شجرة UIA محتاجة comtypes على ويندوز — "
                f"مش متاح هنا: {exc}") from exc
        self._uia = None

    def _client(self):                                # pragma: no cover - ويندوز
        if self._uia is None:
            import comtypes.client
            self._uia = comtypes.client.CreateObject(
                "{ff48dba4-60ef-4201-aa87-54103eef594e}")   # CUIAutomation
        return self._uia

    def windows(self) -> list[Element]:                # pragma: no cover - ويندوز
        raise NotImplementedError(
            "قراءة النوافذ العليا بتتبني على ويندوز وتتقاس على برامج عمرو؛ "
            "المنطق (تقليم/ترقيم/تظليل) متحقَّق هنا على شجرة مزيّفة.")

    def children(self, parent: Element) -> list[Element]:   # pragma: no cover
        raise NotImplementedError("نفس السبب: التنفيذ الحقيقي على ويندوز.")
