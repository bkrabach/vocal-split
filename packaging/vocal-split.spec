# Executed only in the isolated tracked-source staging directory by build.py.
from pathlib import Path
import os
import sys

from PyInstaller.utils.hooks import collect_all, collect_submodules

stage = Path(SPECPATH)
# Only the explicit builder flag opts in. Ambient signing credentials alone must
# not change unsigned builds. PyInstaller signs Python/Tk BEFORE vendor insertion.
identity = None
if os.environ.get("VOCAL_SPLIT_SIGN_MACOS") == "1":
    identity = os.environ.get("AMPLIFIER_SIGNING_IDENTITY", "")
    if (sys.platform != "darwin" or
            not identity.startswith("Developer ID Application: ") or
            not identity[26:].strip() or
            os.environ.get("PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR") != "1"):
        raise RuntimeError("Explicit macOS Developer ID signing configuration is required.")
datas = [(str(stage / "vocal_split" / "static"), "vocal_split/static"),
         (str(stage / "notices"), "notices")]
# The complete, upstream-signed Codex tree is staged AFTER freezing. Letting
# PyInstaller process its Mach-O files would rewrite signatures/entitlements
# and invalidate the upstream voice manifests' content hashes.
binaries = []
hiddenimports = collect_submodules("vocal_split")
for package in ("acp", "openai", "websockets", "ddgs", "primp"):
    data, binary, hidden = collect_all(package)
    datas += data
    binaries += binary
    hiddenimports += hidden

a = Analysis([str(stage / "desktop_entry.py")], pathex=[str(stage)],
             binaries=binaries, datas=datas, hiddenimports=hiddenimports,
             excludes=["playwright", "mcp"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Vocal Split",
          debug=False, strip=False, upx=False, console=False,
          argv_emulation=False, target_arch=None, codesign_identity=identity,
          entitlements_file=None, disable_windowed_traceback=True)
collection = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Vocal Split")
if sys.platform == "darwin":
    app = BUNDLE(collection, name="Vocal Split.app", icon=None,
                 bundle_identifier="com.bkrabach.vocal-split",
                 info_plist={"CFBundleShortVersionString": "0.2.2",
                             "CFBundleVersion": "0.2.2",
                             "NSHighResolutionCapable": True,
                             "LSMinimumSystemVersion": "11.0"})