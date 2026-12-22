"""Explicit deep repair vs conservative user-only circuit breaker."""
import os
from .probe import tls, endpoint
from .tune_bridge import call

KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


def current(static_only=False):
    if os.name != "nt":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as key:
            def read(name):
                try:
                    return winreg.QueryValueEx(key, name)[0]
                except FileNotFoundError:
                    return None
            if static_only and read("AutoConfigURL"):
                return None
            if read("ProxyEnable"):
                return read("ProxyServer")
    except FileNotFoundError:
        pass
    return None


def local(server):
    addr = endpoint(server)
    return bool(addr and addr[0].lower() in ("127.0.0.1", "localhost", "::1") and "=" not in server)


def inspect_proxy(server, test=tls):
    if not server:
        return "NONE"
    result = test(server)
    if result == "ok":
        return "ALIVE"
    if result in ("auth", "unsupported") or not local(server) or test() != "ok":
        return "UNKNOWN"
    return "DEAD"


def deep_clean():
    result = call("proxy", admin=True)
    for name in list(os.environ):
        if name.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "FTP_PROXY"):
            os.environ.pop(name, None)
    return result


class Breaker:
    def __init__(self):
        self.server = None
        self.failures = 0

    def check(self, server, test=tls, mutate=call):
        if self.server != server:
            self.server, self.failures = server, 0
        if not local(server):
            self.failures = 0
            return "skip"
        result = test(server)
        if result in ("ok", "auth", "unsupported") or test() != "ok":
            self.failures = 0
            return result
        self.failures += 1
        if self.failures < 3:
            return "suspect"
        self.failures = 0
        if mutate("fuse", expected=server) is False:
            return "skip"
        return "disabled"
