"""Windows-only build entry. Runtime never imports PyInstaller."""
import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
DIST = ROOT/"dist"


def main():
    if os.name!="nt":
        raise SystemExit("请在 Windows 10/11 或 Windows CI 上构建 EXE。")
    python = ROOT/".venv"/"Scripts"/"python.exe"
    if not (python.is_file() and (ROOT/".venv"/"Lib"/"site-packages"/"PyInstaller"/"__main__.py").is_file()):
        python = Path(sys.executable)
    if python==Path(sys.executable) and importlib.util.find_spec("PyInstaller") is None:
        raise SystemExit("缺少打包工具，请先执行 python -m pip install pyinstaller")
    subprocess.run([str(python),"-m","PyInstaller","--clean","--noconfirm",
                    "--distpath",str(DIST),"CampusNetKit.spec"],cwd=ROOT,check=True)
    exe = DIST/"CampusNetKit.exe"
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    (DIST/"SHA256SUMS.txt").write_bytes(f"{digest}  {exe.name}\r\n".encode("ascii"))
    print(exe, digest)


if __name__=="__main__":
    main()
