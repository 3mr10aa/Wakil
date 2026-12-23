"""قراءة شجرة UIA من ويندوز — **لم تُشغَّل ولا مرة** (بيئتنا لينكس).

مكتوبة على واجهة comtypes الرسمية لـUI Automation، وكل خطوة فيها محاطة بـtry
عشان أي فشل يطلع كسبب مكتوب مش كسقوط. أول تشغيل حقيقي ليها هو على جهاز عمرو،
واللي بيقيسها `tools/measure_perception.py` وهو اللي هيقول إذا كانت شغالة.
"""
from __future__ import annotations

import sys
from typing import Iterator

from .perception import Element

#: أقصى عدد عناصر بنقراها من نافذة واحدة قبل ما نقف — حماية من شجر عملاقة.
MAX_NODES = 4000

UIA_ControlTypePropertyId = 30012
UIA_NamePropertyId = 30005
UIA_IsOffscreenPropertyId = 30022
UIA_IsEnabledPropertyId = 30010
UIA_IsPasswordPropertyId = 30019
UIA_ValueValuePropertyId = 30045
UIA_BoundingRectanglePropertyId = 30001
UIA_RuntimeIdPropertyId = 30000
UIA_ControlTypePropertyId = 30012

_CONTROL_NAMES = {
    50000: "Window", 50001: "Pane", 50002: "Pane", 50003: "Pane",
    50004: "Text", 50005: "Text", 50006: "Edit", 50007: "Button",
    50008: "Button", 50009: "ComboBox", 50010: "CheckBox", 50011: "RadioButton",
    50012: "MenuItem", 50013: "MenuItem", 50014: "MenuItem", 50015: "MenuItem",
    50016: "MenuItem", 50017: "MenuItem", 50018: "Tab", 50019: "TabItem",
    50020: "ToolTip", 50021: "Document", 50022: "Group", 50023: "List",
    50024: "ListItem", 50025: "ListItem", 50026: "Tree", 50027: "TreeItem",
    50028: "Slider", 50029: "Spinner", 50030: "Image", 50031: "StatusBar",
    50032: "Text", 50033: "ToolBar", 50034: "MenuBar", 50035: "Menu",
    50036: "Hyperlink", 50037: "SplitButton", 50038: "DataGrid",
    50039: "DataItem", 50040: "Table",
}


def _uia():
    import comtypes.client
    return comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}")


def _prop(node, pid, default=None):
    try:
        return node.GetCurrentPropertyValue(pid)
    except Exception:
        return default


def _rect(node) -> tuple[int, int, int, int]:
    r = _prop(node, UIA_BoundingRectanglePropertyId)
    try:
        left, top, width, height = r
        return int(left), int(top), int(left + width), int(top + height)
    except Exception:
        return 0, 0, 0, 0


def _walk(node, hwnd: int, depth: int, budget: list[int]) -> Iterator[Element]:
    if depth > 8 or budget[0] <= 0:
        return
    budget[0] -= 1
    try:
        walker = node.CreateTreeWalker()
        child = walker.GetFirstChildElement(node) if walker else None
    except Exception:
        child = None
    kids = []
    while child is not None and budget[0] > 0:
        kids.append(child)
        try:
            child = walker.GetNextSiblingElement(child)
        except Exception:
            child = None
    children = []
    for kid in kids:
        children.extend(_walk(kid, hwnd, depth + 1, budget))
    left, top, right, bottom = _rect(node)
    ct = int(_prop(node, UIA_ControlTypePropertyId, 0) or 0)
    runtime = _prop(node, UIA_RuntimeIdPropertyId)
    rid = "-".join(str(x) for x in runtime) if runtime else f"d{depth}-{budget[0]}"
    return iter([Element(
        hwnd=hwnd, runtime_id=rid,
        name=str(_prop(node, UIA_NamePropertyId, "") or ""),
        control_type=_CONTROL_NAMES.get(ct, f"Type{ct}"),
        left=left, top=top, right=right, bottom=bottom,
        enabled=bool(_prop(node, UIA_IsEnabledPropertyId, True)),
        offscreen=bool(_prop(node, UIA_IsOffscreenPropertyId, False)),
        is_password=bool(_prop(node, UIA_IsPasswordPropertyId, False)),
        value=str(_prop(node, UIA_ValueValuePropertyId, "") or ""),
        depth=depth, children=children,
    )])


def read_desktop() -> list[Element]:
    """كل نوافذ المستوى الأعلى وشجرتها. أي فشل بيرجع قائمة فاضية — والمتصل
    بيسأل ليه من `last_error()`."""
    global _LAST_ERROR
    _LAST_ERROR = ""
    if sys.platform != "win32":
        _LAST_ERROR = "UIA على ويندوز بس"
        return []
    try:
        auto = _uia()
        root = auto.GetRootElement()
        walker = auto.RawViewWalker
        child = walker.GetFirstChildElement(root)
        out: list[Element] = []
        while child is not None:
            try:
                hwnd = int(_prop(child, 30001, 0) or 0)
                budget = [MAX_NODES]
                out.extend(list(_walk(child, hwnd, 0, budget)))
            except Exception:
                pass
            try:
                child = walker.GetNextSiblingElement(child)
            except Exception:
                child = None
        return out
    except Exception as exc:                              # noqa: BLE001
        _LAST_ERROR = f"{type(exc).__name__}: {exc}"
        return []


_LAST_ERROR = ""


def last_error() -> str:
    return _LAST_ERROR
