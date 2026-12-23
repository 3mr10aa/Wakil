# -*- mode: python ; coding: utf-8 -*-
"""The installer itself: one windowed EXE carrying the app inside it."""
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve()          # .../build
APP = ROOT.parent
PAYLOAD = Path(sys.argv[-1]).parent / "win_dist" if False else Path(r"Z:\tmp\win_dist")

a = Analysis(
    [str(ROOT / "setup_entry.py")],
    pathex=[str(APP)],
    binaries=[],
    datas=[
        (str(Path(r"Z:\tmp\win_dist") / "Wakil.exe"), "payload"),
        (str(APP / "assets"), "payload/assets"),
        (str(APP / "skills"), "payload/skills"),
        (str(APP / "config.toml"), "payload"),
        (str(APP / "build" / "chooser.html"), "payload"),
        (str(Path(r"Z:\tmp\eng") / "engine-trimmed.zip"), "payload"),
    ],
    hiddenimports=[],
    excludes=["tkinter", "pytest", "_pytest", "numpy", "PIL", "pypdf"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="WakilSetup", debug=False, strip=False, upx=False,
    console=False,
    icon=str(APP / "assets" / "wakili.ico") if sys.platform == "win32" else None,
)
