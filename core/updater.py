"""Explicit, same-release GitHub updates. Checking never installs or executes a file."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit, quote

from . import launcher, probe, proxy_fix, runtime_paths, version

_API = "https://api.github.com"
_WEB = "https://github.com"
PACKAGES = ("CampusNetKit.exe", "CampusNetKit-win64.exe")
SUMS = "SHA256SUMS.txt"
MANIFEST = "update.json"
LIMIT = 256*1024*1024
_verified = {}


class UpdateError(RuntimeError):
    pass


def updates_dir():
    return runtime_paths.get_data_dir()/"updates"


def releases_url():
    repo = version.repository()
    if repo.startswith("YOUR_GITHUB_USERNAME/"):
        return _WEB
    return f"{_WEB}/{repo}/releases"


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlsplit(newurl)
        if not (u.scheme=="https" and u.hostname and not u.username and
                (u.hostname=="github.com" or u.hostname.endswith(".githubusercontent.com"))):
            raise UpdateError("下载被重定向到非 GitHub 站点，请检查网络认证或代理。")
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def _openers():
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}),_Redirect())
    server = proxy_fix.current()
    endpoint = probe.endpoint(server)
    proxy = urllib.request.getproxies().get("https")
    alive = False
    if endpoint:
        host,port = endpoint
        proxy = "http://%s:%d" % (f"[{host}]" if ":" in host else host,port)
        alive = proxy_fix.inspect_proxy(server,test=lambda s=None:probe.tls(s,"github.com",2))=="ALIVE"
    if not proxy:
        return [direct,direct]
    via = urllib.request.build_opener(urllib.request.ProxyHandler({"https":proxy,"http":proxy}),_Redirect())
    return [via,direct] if alive else [direct,via]


def _cancel(event):
    if event and event.is_set():
        raise InterruptedError("已取消更新，原程序和数据均已保留。")


def _transfer(url, limit, target=None, expected_size=0, progress=None, cancel=None):
    _cancel(cancel)
    routes = _openers()
    error = "无法连接 GitHub，请检查代理或校园网登录状态。"
    total = expected_size
    start = time.monotonic()
    for attempt in range(4 if target else 2):
        _cancel(cancel)
        offset = target.tell() if target else 0
        headers = {"User-Agent":f"CampusNetKit/{version.APP_VERSION}", "Accept-Encoding":"identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        try:
            req = urllib.request.Request(url,headers=headers)
            with routes[attempt%len(routes)].open(req,timeout=10) as response:
                if response.status==206:
                    m = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",response.headers.get("Content-Range",""))
                    if not m or int(m[1])!=offset or int(m[2])+1!=int(m[3]):
                        raise UpdateError("服务器返回了错误的续传范围，已停止下载。")
                    length = int(m[3])
                elif response.status==200:
                    if offset:
                        target.seek(0)
                        target.truncate()
                        offset = 0
                    length = int(response.headers.get("Content-Length") or 0)
                else:
                    raise UpdateError("GitHub 未返回预期的下载内容。")
                if length<0 or length>limit or (total and length and length!=total):
                    raise UpdateError("文件大小与发布记录不符，请重新检查更新。")
                total = total or length
                buf = bytearray()
                while True:
                    _cancel(cancel)
                    chunk = response.read(64*1024)
                    if not chunk:
                        break
                    offset += len(chunk)
                    if offset>limit or (total and offset>total):
                        raise UpdateError("下载内容超出预期长度，已停止。")
                    if target:
                        target.write(chunk)
                    else:
                        buf.extend(chunk)
                    if progress:
                        progress(offset,total,offset/max(.01,time.monotonic()-start))
                if total and offset!=total:
                    raise OSError("incomplete")
                _cancel(cancel)
                return bytes(buf)
        except InterruptedError:
            raise
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (403,429):
                error = "GitHub 暂时限制了请求，请稍后重试或手动下载。"
                if url.startswith(_API+"/") and (exc.code==429 or exc.headers.get("X-RateLimit-Remaining")=="0"):
                    raise UpdateError(error) from exc
            elif exc.code==404:
                error = "找不到公开发行版，请确认仓库地址及是否已经发布。"
            else:
                error = f"GitHub 请求失败（HTTP {exc.code}），可稍后重试。"
        except (TimeoutError,urllib.error.URLError,OSError,http.client.HTTPException):
            error = "连接 GitHub 超时或中断，请检查代理、校园网认证，或手动下载。"
        except ValueError as exc:
            raise UpdateError("GitHub 返回的数据格式异常，请检查网络。") from exc
    _cancel(cancel)
    raise UpdateError(error)


def check_for_update():
    repo = version.repository()
    if repo.startswith("YOUR_GITHUB_USERNAME/"):
        return dict(ok=False,available=False,message="尚未配置 GitHub 仓库地址",html_url=_WEB)
    # The stable release asset is served by github.com, without a REST API request.
    # Fall back to the API for older releases, forks and unavailable assets.
    try:
        raw = _transfer(f"{_WEB}/{repo}/releases/latest/download/{MANIFEST}",256*1024)
        return _parse_release(raw,repo,"manifest")
    except UpdateError:
        raw = _transfer(f"{_API}/repos/{repo}/releases/latest", 2*1024*1024)
        return _parse_release(raw,repo,"api")


def _parse_release(raw, repo, source):
    try:
        data = json.loads(raw.decode("utf-8"))
        tag = data["tag_name"]
        newer = version.compare_versions(version.APP_VERSION,tag)<0
        if tag!=tag.strip() or data.get("draft") or data.get("prerelease"):
            raise ValueError()
        if source=="manifest" and (data.get("schema")!=1 or data.get("repo")!=repo):
            raise ValueError()
        if any(data.get(key) is not None and not isinstance(data[key],str)
               for key in ("name","body","published_at")):
            raise ValueError()
        base = f"{_WEB}/{repo}/releases"
        html = data.get("html_url") or f"{base}/tag/{tag}"
        if html not in (f"{base}/tag/{t}" for t in (tag,quote(tag,safe=""))):
            raise ValueError()
        assets = {}
        for item in data.get("assets",[]):
            name = item["name"]
            if name not in (*PACKAGES,SUMS):
                continue
            url = item["browser_download_url"]
            if name in assets or url not in (f"{base}/download/{t}/{name}" for t in (tag,quote(tag,safe=""))):
                raise ValueError()
            size = int(item.get("size",0))
            if not 0<=size<=LIMIT:
                raise ValueError()
            assets[name] = dict(name=name,url=url,size=size)
        package = next((assets[n] for n in PACKAGES if n in assets),None)
        if source=="manifest" and (not package or SUMS not in assets or
                                   not package["size"] or not assets[SUMS]["size"]):
            raise ValueError()
        return dict(ok=True,repo=repo,current=version.APP_VERSION,tag_name=tag,available=newer,source=source,
                    name=data.get("name") or tag,body=data.get("body") or "本版本未提供更新说明。",
                    published_at=data.get("published_at") or "",html_url=html,
                    asset=package,
                    checksum=assets.get(SUMS))
    except (KeyError,TypeError,ValueError,AttributeError) as exc:
        raise UpdateError("发布信息不完整或链接不属于本次发布，请打开 GitHub 核对。") from exc


def expected_hash(release, cancel_event=None):
    asset, sums = release["asset"],release["checksum"]
    if not asset or not sums:
        raise UpdateError("本次发布缺少 EXE 或 SHA256SUMS.txt，无法自动更新。")
    raw = _transfer(sums["url"],128*1024,expected_size=sums["size"],cancel=cancel_event)
    matches = []
    for line in raw.decode("utf-8-sig","replace").splitlines():
        m = re.fullmatch(r"([0-9a-fA-F]{64})[ \t]+\*?"+re.escape(asset["name"]),line)
        if m:
            matches.append(m[1].lower())
    if len(matches)!=1:
        raise UpdateError("校验清单缺少唯一匹配的文件名，已停止更新。")
    return matches[0]


def digest(path):
    h = hashlib.sha256()
    with open(path,"rb") as f:
        for block in iter(lambda:f.read(256*1024),b""):
            h.update(block)
    return h.hexdigest()


def download_update(asset, expected_sha256, progress_cb=None, cancel_event=None):
    if asset["name"] not in PACKAGES or not re.fullmatch("[0-9a-fA-F]{64}",expected_sha256):
        raise UpdateError("文件名或校验值无效。")
    folder = updates_dir()
    folder.mkdir(parents=True,exist_ok=True)
    part = folder/(asset["name"]+".part")
    ready = folder/asset["name"]
    with launcher.exclusive(folder/"download.lock"):
        if (folder/"apply_update.cmd").exists():
            raise UpdateError("上一次替换仍在进行，请稍后重试。")
        part.unlink(missing_ok=True)
        try:
            with part.open("xb") as out:
                url = asset.get("url") or asset["browser_download_url"]
                _transfer(url,LIMIT,out,asset.get("size",0),progress_cb,cancel_event)
            _cancel(cancel_event)
            if not part.stat().st_size or digest(part)!=expected_sha256.lower():
                raise UpdateError("SHA-256 校验失败，已删除下载文件，原程序未变。")
            _cancel(cancel_event)
            part.replace(ready)
            _verified[ready.resolve()] = expected_sha256.lower()
            return ready
        finally:
            part.unlink(missing_ok=True)


# Fixed ASCII commands only. Pass paths in the environment so cmd never reparses them.
# The onefile bootloader can keep the old image locked after its Python child exits.
_SWAP = r"""
$ErrorActionPreference='Stop';
$exe=$env:CNK_CURRENT;
$new=$env:CNK_READY;
$old=$exe+'.old';
$limit=[DateTime]::UtcNow.AddSeconds(20);
$backup=$false;
$installed=$false;
function Get-FileHashHex($path) {
    $stream=[IO.File]::OpenRead($path);
    $hash=[Security.Cryptography.SHA256]::Create();
    try { return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','') }
    finally { $hash.Dispose(); $stream.Dispose() }
};
try {
    $process=Get-Process -Id __PID__ -ErrorAction SilentlyContinue;
    if ($process -and !$process.WaitForExit(20000)) {throw 'Application still running'};
    if ([IO.File]::Exists($old)) {throw 'Previous backup still exists'};
    if ((Get-FileHashHex $new) -ne '__HASH__') {throw 'Checksum mismatch'};
    while (!$backup) {
        try { [IO.File]::Move($exe,$old); $backup=$true }
        catch { if ([DateTime]::UtcNow -ge $limit) {throw}; Start-Sleep -Milliseconds 250 }
    };
    [IO.File]::Move($new,$exe);
    $installed=$true;
    if ((Get-FileHashHex $exe) -ne '__HASH__') {throw 'Checksum mismatch'};
    $test=Start-Process -FilePath $exe -ArgumentList '--version' -WindowStyle Hidden -PassThru;
    if (!$test.WaitForExit(20000) -or $test.ExitCode -ne 0) {throw 'Startup test failed'};
    Start-Process -FilePath $exe -WorkingDirectory ([IO.Path]::GetDirectoryName($exe));
    $backup=$false;
    [IO.File]::Delete($old)
} catch {
    [IO.File]::WriteAllText($env:CNK_ERROR,$_.Exception.Message);
    if ($backup) {
        if ($installed) { [IO.File]::Move($exe,$new) };
        [IO.File]::Move($old,$exe);
        Start-Process -FilePath $exe -WorkingDirectory ([IO.Path]::GetDirectoryName($exe))
    };
    exit 1
}
"""


def render_update_cmd(current_pid, sha256):
    if not isinstance(current_pid,int) or current_pid<=0 or not re.fullmatch("[a-f0-9]{64}",sha256):
        raise UpdateError("更新参数无效。")
    ps = " ".join(_SWAP.split()).replace("__PID__",str(current_pid)).replace("__HASH__",sha256)
    lines = ["@echo off","setlocal DisableDelayedExpansion",
             r'"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -WindowStyle Hidden -Command "'+ps+'"',
             'del /q "%~f0"']
    return ("\r\n".join(lines)+"\r\n").encode("ascii")


def apply_exe_update(downloaded_exe, current_exe, current_pid, expected_sha256=None):
    if not runtime_paths.is_frozen() or os.name!="nt":
        raise UpdateError("当前为源码开发版，请另存新版 EXE 或用 git pull 更新源码。")
    current = Path(current_exe).resolve()
    ready = Path(downloaded_exe).resolve()
    folder = updates_dir()
    if (current!=Path(sys.executable).resolve() or current_pid!=os.getpid() or
            ready.parent!=folder.resolve() or ready.name not in PACKAGES or current==ready):
        raise UpdateError("更新目标不符合当前程序路径。")
    if current.with_name(current.name+".old").exists():
        raise UpdateError("已有 .old 备份，请先检查上次更新结果。")
    if expected_sha256 is None:
        expected_sha256 = _verified.get(ready)
    if not expected_sha256:
        raise UpdateError("缺少已验证的更新记录，请重新下载。")
    if digest(ready)!=expected_sha256:
        ready.unlink(missing_ok=True)
        raise UpdateError("待安装文件已变化，请重新下载。")
    cmd = folder/"apply_update.cmd"
    payload = render_update_cmd(current_pid,expected_sha256)
    env = dict(os.environ,CNK_CURRENT=str(current),CNK_READY=str(ready),
               CNK_ERROR=str(folder/"update_error.txt"),PYINSTALLER_RESET_ENVIRONMENT="1")
    shell = Path(os.environ["SystemRoot"])/"System32"/"cmd.exe"
    with cmd.open("xb") as f:
        f.write(payload)
    try:
        return subprocess.Popen([str(shell),"/d","/c","apply_update.cmd"],cwd=str(folder),
                                env=env,creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError:
        cmd.unlink(missing_ok=True)
        raise
