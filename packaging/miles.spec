# PyInstaller recipe. Build with:  pyinstaller packaging/miles.spec
# Windows: Miles.exe (no console window). macOS: Miles.app. Linux: miles.
import sys
from pathlib import Path

ROOT = Path(SPECPATH).parent
WIN, MAC = sys.platform == "win32", sys.platform == "darwin"

a = Analysis([str(ROOT / "packaging" / "entry.py")], pathex=[str(ROOT)],
             datas=[(str(ROOT / "miles" / "web"), "miles/web")],
             hiddenimports=["certifi"], excludes=["tkinter", "unittest", "pydoc"])
pyz = PYZ(a.pure)

if MAC:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Miles", console=False)
    coll = COLLECT(exe, a.binaries, a.datas, name="Miles")
    app = BUNDLE(coll, name="Miles.app", bundle_identifier="com.deowolfdevs.miles",
                 info_plist={"LSUIElement": True, "CFBundleShortVersionString": "0.1.2"})
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="Miles" if WIN else "miles",
              console=not WIN, upx=False)
