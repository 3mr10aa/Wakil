# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: one Wakil.exe, no console window, no browser tab.

Two things here are load-bearing and were both easy to get wrong:

* ``console=False`` — the app is a window, so there is no black console to
  flash on start. Everything the app would have printed goes to
  ``logs\\app.log`` next to the EXE instead (agent/app.py).
* ``agent/catalog/providers.json`` is read at runtime through
  ``Path(__file__).with_name("catalog")`` (agent/provider_layer.py). It is not
  an import, so nothing pulls it in automatically; without this line the EXE
  ships with no provider catalogue and the model list silently empties.
"""
import os
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve()                  # .../build
APP = ROOT.parent                                # package root
ICON = APP / "assets" / "wakili.ico"

def _datas():
    """البيانات اللي لازم تكون جوّه الـEXE: الكتالوج + المحرك + المهارات + الإعداد."""
    items = [(str(APP / "agent" / "catalog" / "providers.json"), "agent/catalog")]
    engine = APP / "engine"
    if engine.is_dir():
        items += [(str(p), "engine") for p in sorted(engine.glob("*")) if p.is_file()]
    skills = APP / "skills"
    if skills.is_dir():
        items += [(str(p), "skills") for p in sorted(skills.glob("*")) if p.is_file()]
    cfg = APP / "config.toml"
    if cfg.is_file():
        items.append((str(cfg), "."))
    return items


a = Analysis(
    [str(ROOT / "entry.py")],
    pathex=[str(APP)],
    binaries=[],
    datas=_datas(),
    # الوحدات اللي بتتستورد جوّه دوال (lazy) لازم تتكتب بالاسم هنا، وإلا
    # PyInstaller ما بيحطّهاش في الـEXE والتطبيق يقع وقت الاستخدام.
    hiddenimports=["agent.app", "webview", "webview.platforms.edgechromium",
                    "webview.platforms.winforms",
                    "agent.model_cleanup", "agent.gguf_fetch", "agent.model_jobs",
                    "agent.placement", "agent.mission", "agent.handover"],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "_pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

# One file is the shipped shape. WAKILI_ONEDIR=1 builds the same bundle as a
# folder instead — used only where a single compressed archive takes longer
# than the machine running the check allows; the code path is identical.
ONEDIR = os.environ.get("WAKILI_ONEDIR") == "1"
ICON_ARG = str(ICON) if sys.platform == "win32" and ICON.is_file() else None

if ONEDIR:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Wakil",
              debug=False, bootloader_ignore_signals=False, strip=False,
              upx=False, console=False, disable_windowed_traceback=False,
              icon=ICON_ARG)
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False,
                   name="Wakil")
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name="Wakil",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        icon=ICON_ARG,
    )
