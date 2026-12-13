# PyInstaller spec for the Mac app: dist/Orchestra Personnel.app
# Built by packaging/mac/build_mac.sh, on a Mac (GitHub Actions does it: .github/workflows/mac.yml).
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parent.parent
VERSION = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "orchestra" / "__init__.py").read_text()).group(1)
ICON = ROOT / "build" / "mac" / "icon.png"        # drawn by build_mac.sh; PyInstaller turns it into .icns

datas = [
    (str(ROOT / "orchestra" / "templates"), "orchestra/templates"),
    (str(ROOT / "orchestra" / "static"), "orchestra/static"),
    (str(ROOT / "data"), "data"),
]
datas += collect_data_files("tzdata") + collect_data_files("certifi") + collect_data_files("webview")
datas += copy_metadata("APScheduler")       # its triggers are found through package metadata

hidden = (collect_submodules("orchestra") + collect_submodules("apscheduler")
          + collect_submodules("keyring.backends.macOS") + collect_submodules("sqlalchemy.dialects.sqlite")
          + ["waitress", "tzlocal"])

a = Analysis(
    [str(ROOT / "desktop.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "PIL", "clr_loader", "pythonnet"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Orchestra Personnel",
          console=False, argv_emulation=False, codesign_identity=None)
coll = COLLECT(exe, a.binaries, a.datas, name="Orchestra Personnel")
app = BUNDLE(
    coll,
    name="Orchestra Personnel.app",
    icon=str(ICON) if ICON.exists() else None,
    bundle_identifier="io.github.jumpybutschooled.orchestrapersonnel",
    version=VERSION,
    info_plist={
        "CFBundleName": "Orchestra Personnel",
        "CFBundleDisplayName": "Orchestra Personnel",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "11.0",
        "NSHumanReadableCopyright": "Orchestra Personnel",
    },
)
