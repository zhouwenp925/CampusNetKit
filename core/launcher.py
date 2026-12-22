"""Per-directory singleton with a cooperative PID + nonce stop signal."""
import ctypes as c
import json
import os
from contextlib import contextmanager
from pathlib import Path
import secrets
import threading
import time

from . import DATA, atomic
from .tune_bridge import call


@contextmanager
def exclusive(path):
    path = Path(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    if os.name == "nt":
        kernel = c.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.restype = c.c_void_p
        # OPEN_ALWAYS, no sharing, FILE_FLAG_DELETE_ON_CLOSE.
        handle = create(str(path), 0x40000000, 0, None, 4, 0x04000000, None)
        if handle in (None, c.c_void_p(-1).value):
            raise c.WinError(c.get_last_error())
        try:
            yield
        finally:
            kernel.CloseHandle(c.c_void_p(handle))
    else:
        import fcntl
        with path.open("a+b") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                path.unlink(missing_ok=True)


@contextmanager
def keeper(folder=DATA):
    pidfile = folder / "keeper.pid"
    signal = folder / "keeper.stop"
    with exclusive(folder / "keeper.lock"):
        token = dict(pid=os.getpid(), nonce=secrets.token_hex(16))
        signal.unlink(missing_ok=True)
        atomic(pidfile, token)
        event = threading.Event()

        def watch():
            while not event.wait(.25):
                try:
                    if json.loads(signal.read_text("utf-8")) == token:
                        event.set()
                except (OSError, ValueError):
                    continue

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            yield event
        finally:
            event.set()
            watcher.join()
            pidfile.unlink(missing_ok=True)
            signal.unlink(missing_ok=True)


def stop(folder=DATA, timeout=45):
    pidfile = folder / "keeper.pid"
    signal = folder / "keeper.stop"
    lock = folder / "keeper.lock"
    if not pidfile.exists():
        return "没有正在运行的守护"
    try:
        with exclusive(lock):
            pidfile.unlink(missing_ok=True)
            signal.unlink(missing_ok=True)
            return "已清理过期 PID"
    except OSError:
        pass
    token = json.loads(pidfile.read_text("utf-8"))
    atomic(signal, token)
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if not pidfile.exists() or not lock.exists():
            return "已停止 PID %d" % token["pid"]
        time.sleep(.2)
    raise TimeoutError("已通知守护退出，当前系统调用尚未完成，请稍后复查")


def links():
    return call("links")
