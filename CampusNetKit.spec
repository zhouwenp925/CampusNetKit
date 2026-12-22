# PyInstaller single-file build. Include no files from data/ or the build environment.
from PyInstaller.utils.hooks import collect_submodules

a = Analysis(["campus_netkit.py"], pathex=[SPECPATH], binaries=[],
             datas=[("scripts/win_tune.ps1", "scripts")],
             hiddenimports=collect_submodules("core") + ["gui_app", "tkinter.ttk"],
             excludes=["PyInstaller", "unittest"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="CampusNetKit",
          debug=False, strip=False, upx=False, console=False)
