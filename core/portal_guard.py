"""Browser-only portal reminders and a conservative loopback proxy breaker."""
import ctypes
import os
import time

from . import DATA, launcher, net_env, proxy_fix, tune_bridge

REMINDER = "检测到校园网已掉线，需要重新登录认证"
PROTECTED = "已备份并关闭失效的本机代理，网页可恢复直连。"


class PortalGuard:
    def __init__(self, remind, cooldown=300):
        self.remind = remind
        self.cooldown = cooldown
        self.next_notice = 0
        self.url = None
        self.status = None

    def update(self, status, url=None, now=None):
        now = time.monotonic() if now is None else now
        self.status = status
        if status == "online":
            self.next_notice = 0
            self.url = None
        elif status == "portal":
            self.url = net_env.safe_login_url(url) or net_env.FALLBACK
            if now >= self.next_notice:
                self.next_notice = now + self.cooldown
                self.remind(self.url)

    def later(self):
        self.next_notice = time.monotonic() + self.cooldown


def native_notice(event, value):
    """Used by the command line and minimal Python installations without Tk."""
    if event not in ("portal", "protected"):
        return
    prompt = REMINDER + "\n现在打开浏览器登录吗？" if event == "portal" else PROTECTED
    if os.name == "nt":
        flags = 0x40000 | 0x40 | (4 if event == "portal" else 0)
        if ctypes.windll.user32.MessageBoxW(None, prompt, "CampusNetKit", flags) == 6:
            net_env.open_login(value)
    else:
        print(prompt)


def run(interval=60, fuse=True, once=False, notify=native_notice, cancel=None, guard=None):
    """Single instance shared by the desktop, standalone launcher and CLI."""
    if interval < 15:
        raise ValueError("间隔至少 15 秒")
    with launcher.keeper() as stop:
        def stopped():
            return stop.is_set() or (cancel is not None and cancel.is_set())

        def mutate(action, **params):
            with launcher.exclusive(DATA / "smart.lock"):
                if stopped() or (DATA / "continuous.lock").exists() or net_env.detect()[0] != "online":
                    return False
                tune_bridge.call(action, **params)
                notify("protected", PROTECTED)

        guard = guard or PortalGuard(lambda url: notify("portal", url))
        breaker = proxy_fix.Breaker()
        previous = None
        log = DATA / "keeper.log"
        notify("started", None)
        while not stopped():
            try:
                # The continuous session owns alerts and repairs while it holds the lease.
                if (DATA / "continuous.lock").exists():
                    if once:
                        return "持续加速正在接管保护"
                    stop.wait(.5)
                    breaker.failures = 0
                    continue
                state, url = net_env.detect()
                if stopped():
                    break
                if (DATA / "continuous.lock").exists():
                    continue
                guard.update(state, url)
                notify("state", (state, url))
                if fuse and state == "online":
                    proxy = breaker.check(proxy_fix.current(static_only=True), mutate=mutate)
                else:
                    breaker.failures = 0
                    proxy = "skip"
                line = {"online": "已联网", "offline": "连接中断", "portal": "需要登录"}[state]
                if proxy == "disabled":
                    line += " · 已关闭失效代理"
                elif proxy == "suspect":
                    line += " · 正在复查本机代理"
            except (OSError, RuntimeError, ValueError):
                line = "检查暂未完成，稍后重试"
            if previous != line or once:
                mode = "w" if log.exists() and log.stat().st_size > 256000 else "a"
                with log.open(mode, encoding="utf-8") as f:
                    print(time.strftime("%Y-%m-%d %H:%M:%S"), line, file=f)
                previous = line
            until = time.monotonic() + interval
            if once:
                break
            while not stopped() and time.monotonic() < until:
                stop.wait(min(.5, max(0, until - time.monotonic())))
        return previous or "守护已停止"
