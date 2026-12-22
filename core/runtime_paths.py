"""Portable app paths. Only read bundled resources from the extraction directory."""
import os
from pathlib import Path
import sys

_SOURCE = Path(__file__).resolve().parent.parent


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def get_resource_dir():
    return Path(sys._MEIPASS) if is_frozen() else _SOURCE


def get_app_dir():
    return Path(sys.executable).resolve().parent if is_frozen() else _SOURCE


def get_data_dir():
    return get_app_dir() / "data"


def build_self_command(*args):
    if is_frozen():
        return [sys.executable, *args]
    exe = Path(sys.executable)
    if os.name == "nt":
        sibling = exe.with_name("python.exe" if "--menu" in args else "pythonw.exe")
        if sibling.exists():
            exe = sibling
    return [str(exe), str(_SOURCE / "campus_netkit.py"), *args]


def shortcut_target():
    return Path(sys.executable).name if is_frozen() else "Start-CampusNetKit.vbs"


def attach_streams():
    """Windowed bootloaders clear sys.std*. Recover inherited pipes or the invoking console."""
    if not is_frozen() or os.name != "nt":
        return
    import ctypes as c
    import msvcrt
    k = c.windll.kernel32
    k.GetStdHandle.restype = c.c_void_p
    k.AttachConsole(-1)
    for name, index in (("stdout",-11), ("stderr",-12), ("stdin",-10)):
        if getattr(sys,name) is not None:
            continue
        h = k.GetStdHandle(index)
        reading = name == "stdin"
        try:
            if h and h != c.c_void_p(-1).value:
                fd = msvcrt.open_osfhandle(h, os.O_RDONLY if reading else os.O_WRONLY)
                stream = open(fd, "r" if reading else "w", encoding="utf-8",
                              errors="replace", buffering=1)
            else:
                stream = open(os.devnull, "r" if reading else "w")
            setattr(sys,name,stream)
        except OSError:
            setattr(sys,name,open(os.devnull, "r" if reading else "w"))


def notify_cli(command, message, error=False):
    """A windowed EXE may have neither an attached console nor redirected handles."""
    if command not in ("qos", "cc", "ap") or not is_frozen() or os.name != "nt":
        return False
    stream = sys.stderr if error else sys.stdout
    if stream is not None and getattr(stream, "name", None) != os.devnull:
        return False
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, str(message), "CampusNetKit · " + command,
                                    0x10 if error else 0x40)
    return True
