"""Direct Range transfer with bounded memory and durable checkpoints."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

from . import atomic, DIRECT
from .launcher import exclusive


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_hash(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def download_name(url):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", urlsplit(url).path.split("/")[-1]).strip(" .")
    reserved = getattr(os.path, "isreserved", None)
    if not name or (reserved(name) if reserved else Path(name).is_reserved()):
        return "download.bin"
    return name


def fetch(url, output=None, workers=4, block_kb=256, timeout=10, max_retries=8,
          expected=None, quiet=False, progress=None, cancel=None):
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname or u.username:
        raise ValueError("仅支持 HTTP(S) 下载地址")
    if not 1 <= workers <= 32 or not 1 <= block_kb <= 4096 or max_retries < 0 or timeout <= 0:
        raise ValueError("检查并发数 1-32、块大小 1-4096 KiB、重试次数和超时")
    if expected and not re.fullmatch("[a-fA-F0-9]{64}", expected):
        raise ValueError("SHA-256 应为 64 位十六进制")
    path = Path(output or download_name(url)).absolute()
    part, state = (Path(str(path) + s) for s in (".part", ".state"))
    block = block_kb * 1024
    stop = threading.Event()
    lock = threading.Lock()
    retries = 0
    previous = [0, 0]

    def check_cancel():
        if cancel and cancel.is_set():
            raise InterruptedError("已暂停下载")

    def report(have, total, reset=False):
        if not progress:
            return
        now = time.monotonic()
        elapsed = now - previous[0]
        if reset or elapsed >= .2 or have == total:
            speed = 0 if reset else max(0, have - previous[1]) / max(.001, elapsed)
            previous[:] = [now, have]
            progress(have, total, speed)

    def retry(fn):
        nonlocal retries
        attempt = 0
        while not stop.is_set():
            check_cancel()
            try:
                return fn()
            except (OSError, http.client.HTTPException) as exc:
                check_cancel()
                if isinstance(exc, HTTPError):
                    exc.close()
                    if exc.code not in (408, 429) and exc.code < 500:
                        raise
                if max_retries and attempt >= max_retries:
                    raise
                attempt += 1
                with lock:
                    retries += 1
                delay = min(.15 * 2 ** min(attempt, 5), 5) * (.5 + random.random())
                until = time.monotonic() + delay
                while not stop.is_set() and time.monotonic() < until:
                    check_cancel()
                    stop.wait(min(.2, max(0, until-time.monotonic())))
        raise InterruptedError()

    def request(**headers):
        headers.update({"Accept-Encoding": "identity", "User-Agent": "CampusNetKit/1"})
        return DIRECT.open(Request(url, headers=headers), timeout=timeout)

    def discover():
        try:
            with request(Range="bytes=0-0") as r:
                if r.status == 200:
                    return None
                match = re.fullmatch(r"bytes 0-0/(\d+)", r.headers.get("Content-Range", ""))
                if r.status != 206 or not match or len(r.read(2)) != 1:
                    raise ValueError("无效 Range 探测响应")
                etag = r.headers.get("ETag", "")
                validator = (etag if etag and not etag.startswith("W/")
                             else r.headers.get("Last-Modified"))
                return int(match[1]), validator
        except HTTPError as e:
            e.close()
            if e.code != 416:
                raise
            return None

    def stream():
        with request() as r, part.open("wb") as f:
            if r.status != 200:
                raise ValueError("需要完整的 HTTP 200 响应")
            total = int(r.headers.get("Content-Length") or 0)
            report(0, total, True)
            for chunk in iter(lambda: r.read(65536), b""):
                check_cancel()
                f.write(chunk)
                report(f.tell(), total)
            if "Content-Length" in r.headers and f.tell() != int(r.headers["Content-Length"]):
                raise IOError("流式下载提前断开")

    def get_block(i):
        start = i * block
        end = min(size, start + block) - 1
        headers = {"Range": "bytes=%d-%d" % (start, end)}
        if validator:
            headers["If-Range"] = validator
        with request(**headers) as r:
            if (r.status != 206 or r.headers.get("Content-Range") !=
                    "bytes %d-%d/%d" % (start, end, size)):
                raise ValueError("远端内容变化或分块范围错误，请重试")
            if validator and validator not in (r.headers.get("ETag"), r.headers.get("Last-Modified")):
                raise ValueError("文件版本变化")
            data = r.read(end - start + 2)
            if len(data) != end - start + 1:
                raise IOError("分块提前断开")
            return data

    def ranged():
        # Only the coordinator writes the file and checkpoints.
        meta = dict(source=sha(url.encode()), block=block, size=size,
                    validator=validator, expected=expected)
        done = {}
        if part.exists() and part.stat().st_size == size and (validator or expected):
            try:
                saved = json.loads(state.read_text("utf-8"))
                if saved["meta"] == meta:
                    done = saved["done"]
            except (OSError, ValueError, KeyError, TypeError):
                pass
        with part.open("r+b" if part.exists() else "w+b") as f:
            f.truncate(size)
            count = (size + block - 1) // block
            verified = {}
            have = 0
            for i in range(count):
                check_cancel()
                if str(i) in done:
                    f.seek(i * block)
                    if sha(f.read(block)) == done[str(i)]:
                        verified[str(i)] = done[str(i)]
                        have += min(block, size - i * block)
            report(have, size, True)

            def checkpoint():
                f.flush()
                os.fsync(f.fileno())
                atomic(state, dict(meta=meta, done=verified))

            checkpoint()
            last = time.monotonic()
            pending = {}
            missing = (i for i in range(count) if str(i) not in verified)
            with ThreadPoolExecutor(workers) as pool:
                try:
                    while True:
                        check_cancel()
                        while len(pending) < workers:
                            i = next(missing, None)
                            if i is None:
                                break
                            pending[pool.submit(retry, lambda i=i: get_block(i))] = i
                        if not pending:
                            break
                        for job in wait(pending, timeout=.3, return_when=FIRST_COMPLETED).done:
                            i = pending.pop(job)
                            data = job.result()
                            f.seek(i * block)
                            f.write(data)
                            verified[str(i)] = sha(data)
                            have += len(data)
                            report(have, size)
                        if time.monotonic() - last >= 1:
                            checkpoint()
                            last = time.monotonic()
                            if not quiet:
                                print("\r%d/%d 块，重试 %d" % (len(verified), count, retries),
                                      end="", flush=True)
                finally:
                    stop.set()
                    checkpoint()
            if len(verified) != count:
                raise IOError("存在未完成分块")

    with exclusive(Path(str(path) + ".cnk.lock")):
        if path.exists() or part.is_symlink() or state.is_symlink():
            raise FileExistsError("目标已存在或临时文件是链接，请选择其他文件名")
        info = retry(discover)
        if info:
            size, validator = info
            ranged()
        else:
            state.unlink(missing_ok=True)
            retry(stream)
        check_cancel()
        digest = file_hash(part)
        check_cancel()
        if expected and digest != expected.lower():
            state.unlink(missing_ok=True)
            raise ValueError("SHA-256 不匹配，已保留 .part，未发布文件")
        if path.exists():
            raise FileExistsError(path)
        os.replace(part, path)
        state.unlink(missing_ok=True)
        return dict(ok=True, bytes=path.stat().st_size, path=str(path),
                    sha256=digest, retries=retries)
