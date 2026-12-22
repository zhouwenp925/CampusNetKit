# PyInstaller single-file build. Include no files from data/ or the build environment.

a = Analysis(["campus_netkit.py"], pathex=[SPECPATH], binaries=[],
             datas=[("scripts/win_tune.ps1", "scripts")],
             hiddenimports=["gui_app", "tkinter.ttk"],
             excludes=["PyInstaller", "unittest"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="CampusNetKit",
          debug=False, strip=False, upx=False, console=False)
