"""Windows-only build entry. Runtime never imports PyInstaller."""
import hashlib
import json
from datetime import datetime, timezone
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import quote

from core import version

ROOT = Path(__file__).resolve().parent
DIST = ROOT/"dist"


def write_manifest(folder, repo, tag, notes):
    """Publish metadata alongside the executable, using tag-pinned download URLs."""
    base = f"https://github.com/{repo}/releases"
    escaped = quote(tag,safe="")
    data = dict(schema=1,repo=repo,tag_name=tag,name=f"{version.APP_NAME} {tag}",
                html_url=f"{base}/tag/{escaped}",body=notes,
                published_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                assets=[dict(name=name,size=(folder/name).stat().st_size,
                             browser_download_url=f"{base}/download/{escaped}/{name}")
                        for name in ("CampusNetKit.exe","SHA256SUMS.txt")])
    raw = json.dumps(data,ensure_ascii=False,indent=2).encode("utf-8")
    if len(raw)>256*1024:
        raise ValueError("发布清单过大，请精简更新说明")
    (folder/"update.json").write_bytes(raw)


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
    tag = "v"+version.APP_VERSION
    notes = ROOT/".github"/"releases"/(tag+".md")
    write_manifest(DIST,version.GITHUB_REPO,tag,notes.read_text("utf-8") if notes.exists() else "")
    print(exe, digest)


if __name__=="__main__":
    main()
